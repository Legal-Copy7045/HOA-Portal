"""Email transport wrapper (decision D2).

When ``EMAIL_REDIRECT_ALL_TO`` is set (POC only), every message goes to that
one address instead, with the intended recipients noted in the subject. The
seed data uses @example.com addresses, so without this nothing would arrive.
On the test box (``ENVIRONMENT=test``, D132) every message goes to
``TEST_EMAIL_INBOX``, and nothing is sent while that is empty.

Every message also gets a bounce token (D74, comms/bounces.py): an
``X-Portal-Ref`` header, the token inside its Message-ID and, when
``BOUNCE_RETURN_PATH`` is set, a VERP envelope sender. The kind of email
comes from an ``X-Portal-Kind`` header the caller sets (removed before
sending) or from ``with mail_kind("notice"):`` around the send.

The relay is the SMTP server in the EMAIL_* settings, or SMTP2Go's or Amazon SES's
HTTP API with ``EMAIL_PROVIDER=smtp2go`` / ``ses`` (comms/smtp2go.py,
comms/ses.py; no VERP sender then: the provider handles bounces itself and
reports them through its API). With SES chosen and an SMTP2Go key saved,
SMTP2Go sends what SES cannot take (comms/email_backup.py).
Every message handed to the relay is recorded as an ``OutgoingEmail`` (the
token, the relay's message id, the kind, ``with mail_about("arc_decision",
pk):`` and the recipient's keyed hash; never the address or text), so its
delivery can be shown later (comms/delivery.py). Its subject and shortened
addresses are kept apart, for a limited time (D-SENT-LIST, comms/sent_detail.py).
"""

from __future__ import annotations

import contextlib
import copy
import logging
import smtplib
from contextvars import ContextVar

from django.conf import settings
from django.core.mail import get_connection
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)


class EmailUnavailable(Exception):
    """The mail server could not be reached; shown as a friendly page."""


ADDRESS_REFUSED = "address refused"  # EmailSendFailure.reason; the APIs say "rejected"


def smtp_refused_for_good(cause) -> bool:
    """Whether an SMTP server refused this very message or every address of
    it (5xx), not mail in general."""
    if isinstance(cause, smtplib.SMTPRecipientsRefused):
        codes = [answer[0] for answer in cause.recipients.values()]
        return bool(codes) and all(code >= 500 for code in codes)
    return isinstance(cause, smtplib.SMTPDataError) and cause.smtp_code >= 500


FAILURE_CACHE_KEY = "email:last_failure"
# The same without sign-in mail, for the pages of someone not signed in: a code asked for there
# must not change them, or they would tell which addresses have a login (catch-up #407).
TROUBLE_CACHE_KEY = "email:trouble"

KIND_HEADER = "X-Portal-Kind"
REF_HEADER = "X-Portal-Ref"
NOTICE, STATEMENT, DIGEST, BOARD, ACCOUNT = "notice", "statement", "digest", "board", "account"
_kind: ContextVar[str] = ContextVar("portal_mail_kind", default="")
_about: ContextVar[str] = ContextVar("portal_mail_about", default="")
# Sign-in mail (EXP-005, 0.57.0 review): invitations, password and recovery
# links, sign-in and email codes, email confirmations. On a test system it is
# never routed to the tester who caused it (comms/testmail.py), only to the
# addressed tester or the fallback inbox.
_signin: ContextVar[bool] = ContextVar("portal_signin_mail", default=False)


@contextlib.contextmanager
def signin_mail(on: bool = True):
    """Mark the emails sent inside the block as sign-in mail."""
    token = _signin.set(bool(on))
    try:
        yield
    finally:
        _signin.reset(token)


def is_signin_mail() -> bool:
    return _signin.get()


# D-SENT-LIST: mail about someone's own login ("your password was changed"):
# its subject is never kept for the board's list of sent email.
_private: ContextVar[bool] = ContextVar("portal_private_mail", default=False)
# Everyone a board or staff email was meant for, those on a digest included.
# On the list of sent email its subject shows only to them.
_audience: ContextVar[tuple[str, ...]] = ContextVar("portal_mail_audience", default=())


@contextlib.contextmanager
def private_mail(on: bool = True):
    """Mark the emails sent inside the block as private to the person: the
    list of sent email never keeps their subject."""
    token = _private.set(bool(on))
    try:
        yield
    finally:
        _private.reset(token)


def is_private_mail() -> bool:
    return _private.get()


@contextlib.contextmanager
def mail_audience(addresses):
    """Everyone the emails sent inside the block were meant for (one message
    goes to each), before anyone's copy was held for a digest."""
    token = _audience.set(tuple(sorted({a for a in addresses if a})))
    try:
        yield
    finally:
        _audience.reset(token)


class Tried:
    """What became of the emails sent inside ``mail_tried()``. ``lost``: the mail
    service failed and nobody got any of them, so what they were about isn't told yet
    (one held for a digest or by the message hold is neither)."""

    def __init__(self, again: bool = False):
        self.sent = self.failed = 0
        self.again = again

    @property
    def lost(self) -> bool:
        return bool(self.failed) and not self.sent


_tried: ContextVar[Tried | None] = ContextVar("mail_tried", default=None)


@contextlib.contextmanager
def mail_tried(again: bool = False):
    """Count what the mail service took and refused inside the block, also from senders
    that fail silently: a reminder marks itself sent only when it was not ``lost``.
    A notice tried again brings no second digest line or phone notification
    (``comms.notify``, by the notice itself: ``again`` alone also held back one that first
    came due between two tries, #592)."""
    counts = Tried(again)
    token = _tried.set(counts)
    try:
        yield counts
    finally:
        _tried.reset(token)


def may_be_again() -> bool:
    """Inside ``mail_tried``: what is sent now may have been tried before."""
    return _tried.get() is not None


@contextlib.contextmanager
def mail_kind(kind: str):
    """Mark the emails sent inside the block (e.g. official notices, D44), so a
    bounce of one is recognised as such."""
    token = _kind.set(kind)
    try:
        yield
    finally:
        _kind.reset(token)


def said_about() -> str:
    """Inside ``mail_about``: the record the emails are about."""
    return _about.get() or ""


@contextlib.contextmanager
def mail_about(area: str, pk):
    """Mark the emails sent inside the block as being about one record (e.g.
    ``mail_about("arc_decision", decision.pk)``), so their delivery can be
    shown on that record's page."""
    token = _about.set(f"{area}:{pk}"[:40])
    try:
        yield
    finally:
        _about.reset(token)


_API_BACKENDS = {
    "smtp2go": "comms.smtp2go.Smtp2goBackend",
    "ses": "comms.ses.SesBackend",
}


def transport_backend() -> str:
    """The real relay's backend: SMTP2Go's or Amazon SES's API when chosen, else
    the configured one (SMTP; tests use locmem)."""
    from comms import email_api

    api = email_api.selected()
    if api is not None:
        return _API_BACKENDS[api.PROVIDER]
    return settings.EMAIL_TRANSPORT_BACKEND


def provider_name() -> str:
    from comms import email_api

    api = email_api.selected()
    if api is not None:
        return api.PROVIDER
    backend = settings.EMAIL_TRANSPORT_BACKEND
    return "smtp" if backend.endswith("smtp.EmailBackend") else "other"


def default_from() -> str:
    """The sender: Keys and connections (D93), else DEFAULT_FROM_EMAIL."""
    from core import credentials

    return credentials.get("DEFAULT_FROM_EMAIL")


def sender(from_email: str) -> str:
    """Messages built with Django's default sender (``from_email=None``) get
    the sender saved on Keys and connections, without a restart."""
    if not from_email or from_email == settings.DEFAULT_FROM_EMAIL:
        return default_from()
    return from_email


def smtp_options() -> dict:
    """The SMTP server's settings through the accessor (D93): the values saved
    on Keys and connections, else the EMAIL_* settings."""
    from core import credentials

    return {
        "host": credentials.get("EMAIL_HOST"),
        "port": credentials.get("EMAIL_PORT"),
        "username": credentials.get("EMAIL_HOST_USER"),
        "password": credentials.get("EMAIL_HOST_PASSWORD"),
        "use_tls": credentials.get("EMAIL_USE_TLS"),
        "use_ssl": credentials.get("EMAIL_USE_SSL"),
    }


def tag(message):
    """A copy of ``message`` carrying its bounce token (see the module
    docstring). The original is not changed. Never fails the send."""
    from django.core.mail.message import make_msgid
    from django.core.mail.utils import DNS_NAME

    from comms import bounces

    tagged = copy.copy(message)
    tagged.from_email = sender(message.from_email)
    headers = dict(getattr(message, "extra_headers", None) or {})
    names = {k.lower(): k for k in headers}
    kind = headers.pop(names[KIND_HEADER.lower()], "") if KIND_HEADER.lower() in names else ""
    kind = kind or _kind.get() or "other"
    ref = bounces.make_ref(kind, message.recipients())
    headers[REF_HEADER] = ref
    if "message-id" not in names:
        headers["Message-ID"] = make_msgid(idstring=ref, domain=DNS_NAME)
    from comms import email_api

    # SMTP2Go and Amazon SES set their own return path to read bounces; a VERP
    # sender would only be refused there (and by most authenticated SMTP
    # relays too).
    envelope = "" if email_api.selected() is not None else bounces.return_path(ref)
    if envelope:
        if "from" not in names:
            headers["From"] = tagged.from_email or default_from()
        tagged.from_email = envelope
    tagged.extra_headers = headers
    # D117: every message goes out as multipart/alternative with the branded
    # HTML next to its plain text; a failure here sends the plain text alone.
    try:
        from core import email_html

        tagged.alternatives = list(getattr(message, "alternatives", None) or [])
        # Its own list: the inline logo is attached to the copy, never the original.
        tagged.attachments = list(getattr(message, "attachments", None) or [])
        email_html.add_html(tagged, kind)
    except Exception as exc:
        logger.warning("email.html_not_added", extra={"exc_type": type(exc).__name__})
    tagged.portal_ref = ref
    tagged.portal_kind = kind
    tagged.portal_about = _about.get()
    tagged.portal_intended = list(message.recipients())
    # D-SENT-LIST: for the list of sent email, as the caller wrote it (before
    # a test system's or the redirect's own words are added).
    tagged.portal_subject = str(message.subject or "")
    tagged.portal_private = _signin.get() or _private.get() or kind == ACCOUNT
    tagged.portal_audience = _audience.get()
    # D178: what the caller built, before its HTML and bounce token, so a
    # message the pre-launch message hold keeps can be sent again as it was.
    tagged.portal_original = message
    return tagged


def _kind_of(message) -> str:
    """The mail kind a message will be tagged with (its header, else the
    ``mail_kind`` block it is sent in)."""
    headers = getattr(message, "extra_headers", None) or {}
    for key, value in headers.items():
        if key.lower() == KIND_HEADER.lower():
            return str(value)
    return _kind.get()


def _tagged(messages):
    out = []
    for message in messages:
        try:
            out.append(tag(message))
        except Exception as exc:  # a missing token never stops an email
            logger.warning("email.not_tagged", extra={"exc_type": type(exc).__name__})
            out.append(message)
    return out


def failure_code(exc: Exception) -> str:
    """A short code for a failed send: the relay's own code (SMTP2Go) or the
    exception type. Never its message, which can carry addresses."""
    return getattr(exc, "code", "") or type(exc).__name__


def _note_failure(exc: Exception) -> None:
    from django.core.cache import cache
    from django.utils import timezone

    code = failure_code(exc)
    # The type and code only: messages can carry addresses (CLAUDE.md logging rule).
    logger.warning("email.send_failed", extra={"exc_type": type(exc).__name__, "code": code})
    try:
        from comms import email_api

        code = email_api.failure_note(code, exc)
        cache.set(FAILURE_CACHE_KEY, (timezone.now().isoformat(), code), 86400)
        if not is_signin_mail():
            cache.set(TROUBLE_CACHE_KEY, timezone.now().isoformat(), 86400)
    except Exception:  # recording a failure must not fail the request
        logger.warning("email.failure_not_recorded")
    try:
        from comms import delivery

        delivery.note_send_failure(code)
    except Exception:
        logger.warning("email.failure_not_recorded")


def _note_recovery() -> None:
    """A message went out, so mail works again: clear any remembered failure
    (System status "Outgoing email" recovers at once, not a day later)."""
    from django.core.cache import cache

    try:
        cache.delete(FAILURE_CACHE_KEY)
        if not is_signin_mail():
            cache.delete(TROUBLE_CACHE_KEY)
    except Exception:  # clearing must not fail the send
        logger.warning("email.recovery_not_recorded")


def clear_failure() -> None:
    _note_recovery()


class NotPublicHost(OSError):
    """The saved mail server no longer resolves to public addresses only."""

    code = "not_public"


def pin_wanted(host) -> bool:
    """Whether live connections to the mail or IMAP ``host`` are pinned to a
    public address checked at connect time (review EXP-002, 0.46.0): a public
    host name, as Keys and connections accepts, outside local development.
    A name without a dot (Mailpit's ``mailpit``), an IP address or an
    internal name can only come from the server's .env and is used as is."""
    from core import credential_checks

    return bool(host) and not settings.DEBUG and not credential_checks.host_problem(str(host))


def public_only(backend_class):
    """Django's SMTP backend resolving the host once per connection, refusing
    a non-public answer and connecting to that very address (TLS still checks
    the name): a host whose DNS was switched to a private address after its
    Keys-and-connections test is never contacted (DNS rebinding), wherever the
    portal runs. The VM's outbound firewall (D101) stays as the second guard."""
    if not isinstance(backend_class, type):  # replaced in tests
        return backend_class

    class PublicOnlyBackend(backend_class):
        @property
        def connection_class(self):
            from core import credential_checks

            addresses = credential_checks.public_addresses(self.host)
            if not addresses:
                raise NotPublicHost("the mail server is not a public host")
            return credential_checks.pinned_smtp(addresses, ssl=bool(self.use_ssl))

    return PublicOnlyBackend


# What Django's send_mail() and the like pass as connection options; they
# mean "the configured relay" and are not handed to the SMTP2Go API.
_SMTP_KWARGS = ("host", "port", "username", "password", "use_tls", "use_ssl")


class RedirectingBackend(BaseEmailBackend):
    """Sends through the one chosen method only (owner's report, 0.48.0):
    SMTP2Go's API or the SMTP relay, whichever ``EMAIL_PROVIDER`` names, the
    other's settings never mixed in, so having both set up is harmless. The one
    exception is Amazon SES's backup (comms/email_backup.py)."""

    def __init__(self, fail_silently: bool = False, **kwargs):
        super().__init__(fail_silently=fail_silently)
        backend = transport_backend()
        if backend.endswith("smtp.EmailBackend"):
            # send_mail() passes username=None / password=None: None means
            # "the configured value", so the portal's saved login applies
            # (setdefault kept the None, and Django then fell back to the
            # .env login: the relay refused the portal's mail).
            for key, value in smtp_options().items():
                if kwargs.get(key) is None:
                    kwargs[key] = value
            if pin_wanted(kwargs.get("host")):
                from django.utils.module_loading import import_string

                backend_class = public_only(import_string(backend))
                self._inner = backend_class(fail_silently=fail_silently, **kwargs)
                return
        else:
            for key in _SMTP_KWARGS:
                kwargs.pop(key, None)
        self._inner = get_connection(backend, fail_silently=fail_silently, **kwargs)

    def open(self):
        return self._inner.open()

    def close(self):
        return self._inner.close()

    def send_messages(self, email_messages):
        from comms.email_api import EmailApiError

        try:
            sent = self._send(email_messages)
        except (OSError, smtplib.SMTPException, EmailApiError) as exc:
            _note_failure(exc)
            if (counts := _tried.get()) is not None:
                counts.failed += 1
            if self.fail_silently:
                return 0
            raise EmailUnavailable from exc
        if sent:
            _note_recovery()
        return sent

    def _send(self, email_messages):
        from core import environment

        # The test box (D132): everything to the one test inbox, nothing at
        # all without one (TestInboxMissing is an OSError: noted and refused).
        target = environment.email_target()
        # D164: role mail never reaches a person whose role's powers the
        # elevation guard holds off; they get one content-free notice a day.
        from core import elevation

        email_messages = elevation.guard_messages(list(email_messages), _kind_of)
        if not email_messages:
            return 0
        from comms import mailhold

        # D173: the association inbox's own connection test passes the
        # pre-launch message hold; it is recognised before tagging changes it.
        mailhold.mark_inbox_tests(email_messages)
        email_messages = _tagged(email_messages)
        if not target:
            return self._send_and_record(email_messages)
        redirected = []
        for message in email_messages:
            copy_ = copy.copy(message)
            intended = ", ".join(message.to + message.cc + message.bcc)
            copy_.subject = f"[to: {intended}] {message.subject}"
            copy_.to, copy_.cc, copy_.bcc = [target], [], []
            redirected.append(copy_)
        return self._send_and_record(redirected)

    def _send_and_record(self, messages):
        """Send, and record what the relay accepted, also when a later
        message of the batch fails (review BUG-008, 0.44.0): SMTP2Go marks
        each accepted message, so its delivery reports still match and a
        retry is not taken for a first send.

        The pre-launch message hold (D173, ``comms.mailhold``) is the last
        word here, the one point every backend's send goes through: only
        the recipients it allows are handed to the relay."""
        from comms import mailhold

        messages = mailhold.hold_emails(messages)
        if not messages:
            return 0
        from comms import email_backup

        if email_backup.ready():  # D-EMAIL-BACKUP: SES, or SMTP2Go when SES cannot
            return _tally(messages, email_backup.send(messages, fail_silently=self.fail_silently))
        try:
            sent = self._inner.send_messages(messages)
        except Exception as exc:
            accepted = sum(1 for m in messages if getattr(m, "provider_message_id", ""))
            _record(messages, min(accepted, max(len(messages) - 1, 0)))
            _record_failed(messages, exc, accepted)
            raise
        _record(messages, sent)
        refused = [m for m in messages if getattr(m, "send_refused", "")]
        if refused:  # an API relay asked to fail silently
            _record_refused(refused)
        return _tally(messages, sent)


def _tally(messages, sent) -> int:
    """Count for ``mail_tried`` what was handed to the mail service and what it took.
    A silent send raises nothing: the messages it did not take are the failed ones."""
    if (counts := _tried.get()) is not None:
        counts.sent += sent or 0
        counts.failed += max(0, sum(1 for m in messages if m.recipients()) - (sent or 0))
    return sent


def _record_refused(messages) -> None:
    try:
        from comms import delivery

        for reason in {m.send_refused for m in messages}:
            same = [m for m in messages if m.send_refused == reason]
            delivery.record_failed(same, provider=provider_name(), reason=reason)
    except Exception as err:  # the record is missing; the send goes on
        logger.warning("email.failure_not_recorded", extra={"exc_type": type(err).__name__})


def _record(messages, sent: int) -> None:
    """Record what the relay accepted (comms.delivery). Never fails a send."""
    if not sent:
        return
    try:
        from comms import delivery

        delivery.record_sent(messages, all_sent=sent >= len(messages), provider=provider_name())
    except Exception as exc:  # the email went; only its record is missing
        logger.warning("email.not_recorded", extra={"exc_type": type(exc).__name__})


def _record_failed(messages, exc, accepted: int) -> None:
    """Record each message the relay did not take (0.109.0, D-SENDS): an API
    relay marks the ones it took; with SMTP a failure loses the batch from
    the first message it did not take. Never fails the send."""
    try:
        from comms import delivery
        from comms.email_api import EmailApiError

        if isinstance(exc, EmailApiError) or any(
            getattr(m, "provider_message_id", "") for m in messages
        ):
            failed = [m for m in messages if not getattr(m, "provider_message_id", "")]
            reason = getattr(exc, "code", "") or type(exc).__name__
        else:
            # Plain SMTP: the messages before the one that raised may have gone,
            # and nothing says which (0.109.0 review BUG-004).
            failed = list(messages)
            reason = "smtp_stopped" if len(messages) > 1 else type(exc).__name__
            if len(messages) == 1 and smtp_refused_for_good(exc):
                reason = ADDRESS_REFUSED
        delivery.record_failed(failed, provider=provider_name(), reason=reason)
    except Exception as err:  # the record is missing; the failure is still raised
        logger.warning("email.failure_not_recorded", extra={"exc_type": type(err).__name__})


def send_failure_words(exc) -> str:
    """Why a send failed, in words safe to show: SMTP2Go's own reason, or the
    kind of SMTP failure. Never the exception text (it can carry addresses)."""
    import smtplib

    from comms.email_api import EmailApiError

    if isinstance(exc, EmailApiError):
        return f"{exc.NAME}: {exc.words}"
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "the SMTP server refused the user name or password"
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return "the SMTP server refused the sender address"
    if isinstance(exc, smtplib.SMTPException):
        return f"the SMTP server refused it ({type(exc).__name__})"
    if isinstance(exc, OSError):
        return "the SMTP server could not be reached (network or timeout)"
    return ""
