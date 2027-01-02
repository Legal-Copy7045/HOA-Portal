"""Test-system mail goes only to testers (D163, owner 2026-12-01).

On a test system (the same gate as View as a person and re-entering setup
mode: ``core.preview.person_preview_allowed``, demo data allowed on the POC
or in local development, never production settings) nothing the portal
sends may reach anyone but a tester:

* **Email**: the POC's settings name :class:`TestersOnlyBackend` as
  ``EMAIL_BACKEND`` (``core/settings/production.py``, stage ``poc`` with demo
  data). Local development keeps the normal backend (owner 2026-12-01: its
  mail only reaches the local Mailpit catcher, and none may be dropped
  there); production settings never name it (a test and
  the system check ``hoa.E005`` hold that). It wraps the portal's normal
  backend (``core.email.RedirectingBackend``: bounce token, branded HTML,
  delivery record), so every message of every code path passes through it.
  Each message goes to exactly one address:

  1. the tester whose click caused it (the signed-in person of the request,
     the real one behind a demo switch, when their login's address is on
     the Testers list), only when their login holds a board or staff role
     (EXP-001, 0.63.0 review: a homeowner tester gets only mail addressed to
     them, never the board's notice their own click caused);
  2. else the tester who created the item it is about, again only a board or
     staff tester: the record named by
     ``core.email.mail_about`` or by the background job that sends it
     (:data:`ABOUT_ITEMS`, :data:`TASK_ITEMS`; the item's ``created_by``,
     ``requested_by``, applicant... see :data:`CREATOR_FIELDS`);
  3. else a tester it was addressed to (their own sign-in or recovery mail);
     sign-in mail (invitations, password and recovery links, sign-in and
     email codes, email confirmations: ``core.email.signin_mail``) skips
     1 and 2 (EXP-005, 0.57.0 review): a link that lets someone into a login
     goes only to that login's own address when it is a tester's, else to
     the fallback inbox, never to the tester who caused it;
  4. else the fallback inbox (``EMAIL_REDIRECT_ALL_TO``; on the test box
     ``TEST_EMAIL_INBOX``);
  5. else it is dropped and logged by count (never an address).

  The subject starts "[TEST]" (owner 2026-12-03), the body
  opens with a banner naming every original recipient by name and role,
  attachments are kept, and Cc, Bcc, Reply-To and any recipient header are
  removed: no other address is ever handed to the relay.

  Two narrow exceptions (D-TESTMAIL-INBOX, owner 2026-12-04):

  * *The association inbox's connection test* goes out unredirected, so the
    test can pass on a test system: only a message sent inside
    ``comms.inbox_reader.send_connection_test`` (the in-process mark
    :func:`inbox_connection_test`, never the header alone), whose
    ``X-Portal-Inbox-Test`` header is the current ``InboxPollState.test_token``,
    with exactly one To and no Cc, Bcc or Reply-To, to the reply address's
    local part plus "+<code>" or an active topic address's local part at the
    reply address's domain, with the fixed test subject and text and no
    attachment or other part (:func:`inbox_test_target`). Logged by count.
  * *The portal's own reply address* stays as Reply-To (:func:`portal_reply_to`):
    exactly one Reply-To that is the configured reply address with a
    well-formed code (``comms.inbox.code_in``), the inbox feature on, so a
    tester's reply reaches the association inbox. The message itself still
    goes only to the tester; any other Reply-To, Cc and Bcc are removed. A
    reply on a code issued for someone else is held "sender not known for
    that person" by the inbox's matcher, never posted as them.
* **Push**: only to logins on the Testers list (:func:`push_user_ids`,
  :func:`only_testers`); a push for anyone else goes to the tester who
  caused it, or nowhere.
* **Texts**: :class:`TestersSmsProvider` sends to the causing tester's phone
  on the list, else a tester's own number, else the Test phone of the Testers
  page (or the server's ``TEST_SMS_NUMBER``), else nowhere.
* **Paper mail**: PostGrid live keys, Click2Mail production and DocuPost are refused
  (``core.environment.mail_live_refused``).

The Testers list is kept on Server tasks -> Testers (sysadmins; no fresh check since
D168; 404 where the gate is closed), audited by count only.
"""

from __future__ import annotations

import contextlib
import copy
import html
import logging
import re
import secrets
from contextvars import ContextVar
from dataclasses import dataclass

from django.conf import settings

from core.email import RedirectingBackend, tag

logger = logging.getLogger(__name__)

BACKEND = "comms.testmail.TestersOnlyBackend"
MIDDLEWARE = "comms.testmail.TesterCauseMiddleware"
MAX_TESTERS = 50
# Owner 2026-12-03: just "[TEST]"; the banner in the body names who it was for.
SUBJECT_PREFIX = "[TEST]"
BANNER_LINE = "TEST SYSTEM: this email was not sent to the people it was addressed to."
# Headers that could name another recipient; never passed on.
RECIPIENT_HEADERS = frozenset(
    {"to", "cc", "bcc", "reply-to", "resent-to", "resent-cc", "resent-bcc", "sender"}
)
CLICKED, CREATED, OWN, FALLBACK = "clicked", "created", "own", "fallback"
WHY = {
    CLICKED: "you did what sent it",
    CREATED: "you created what it is about",
    OWN: "it was addressed to you",
    FALLBACK: "no tester could be matched, so it went to the fallback inbox",
}


def active() -> bool:
    """A test system: the gate of View as a person (never production)."""
    from core.preview import person_preview_allowed

    return person_preview_allowed()


# --- Who caused it ----------------------------------------------------------------------


@dataclass(frozen=True)
class JobCause:
    task_name: str
    task_kwargs: dict


_cause: ContextVar[object | None] = ContextVar("testmail_cause", default=None)


@contextlib.contextmanager
def caused_by(user_or_id):
    """Mail sent inside the block was caused by this login (a task runner
    that knows the item's actor)."""
    value = getattr(user_or_id, "pk", user_or_id)
    token = _cause.set(int(value) if value else None)
    try:
        yield
    finally:
        _cause.reset(token)


class TesterCauseMiddleware:
    """Remembers the request, so mail sent while it runs (also in its
    after-commit callbacks) is credited to the person who clicked. Only in
    test systems' settings."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _cause.set(request)
        try:
            return self.get_response(request)
        finally:
            _cause.reset(token)


def job_middleware(call_next, context, worker):
    """Procrastinate task middleware (test systems only): mail a background
    job sends is credited to the creator of the item the job is about."""
    job = getattr(context, "job", None)
    token = _cause.set(JobCause(getattr(job, "task_name", ""), dict(job.task_kwargs or {})))
    try:
        return call_next()
    finally:
        _cause.reset(token)


def on_procrastinate_ready(app) -> None:
    """``PROCRASTINATE_ON_APP_READY`` on test systems: add the job middleware."""
    middlewares = list(app.worker_defaults.get("task_middleware") or [])
    if job_middleware not in middlewares:
        middlewares.append(job_middleware)
    app.worker_defaults = {**app.worker_defaults, "task_middleware": middlewares}


# Records named by ``core.email.mail_about(area, pk)``: (model, path to the
# underlying item, "" for the record itself).
ABOUT_ITEMS: dict[str, tuple[str, str]] = {
    "arc_decision": ("arc.Decision", "request"),
    "arc_ack": ("arc.Decision", "request"),  # D-ARC-ACK: approval reminders
    "arc_appeal": ("arc.ArcRequest", ""),  # D-APPEAL-CLEAR: the board is told
    "arc_appeal_reminder": ("arc.Decision", "request"),
    "arc_request": ("arc.ArcRequest", ""),  # D-SENT-LIST: the other ARC emails
    "arc_completion": ("arc.ArcRequest", ""),  # is the project finished?
    "arc_return": ("comms.AfterCommitSend", "target"),  # sent back, or a permit asked for
    "arc_review_started": ("arc.ArcRequest", ""),  # #655: "<request>.<round>"
    "arc_review_due": ("arc.ArcRequest", ""),
    "arc_deemed": ("arc.Decision", "request"),
    "arc_signoff": ("arc.SignoffRequest", "arc_request"),  # 0.109.0: neighbor asks
    "arc_signoff_closed": ("arc.SignoffRequest", "arc_request"),  # told it went on without them
    "agenda_topic": ("governance.TopicRequest", ""),  # D-SENT-LIST
    "meeting_notice": ("governance.Meeting", ""),
    "presidents_letter": ("governance.PublishedLetter", "letter"),
    "board_letter": ("documents.BoardLetter", ""),  # D-LETTER-WAYS
    "work_order": ("operations.WorkOrder", ""),
    "autopay_lapsed": ("payments.PaymentAlert", ""),  # #510
    "autopay_late": ("payments.AutopayEvent", ""),  # D-AUTOPAY-LATE
}
# Background jobs that send mail about one record: task name -> (keyword
# argument holding its id, model, path to the underlying item).
TASK_ITEMS: dict[str, tuple[str, str, str]] = {
    "comms.tasks.email_announcement": ("announcement_id", "comms.Announcement", ""),
    "comms.tasks.send_arc_decision_email": ("decision_id", "arc.Decision", "request"),
    "comms.tasks.send_arc_appeal_email": ("request_id", "arc.ArcRequest", ""),
    "comms.tasks.send_arc_review_email": ("request_id", "arc.ArcRequest", ""),
    "comms.tasks.send_arc_deemed_email": ("decision_id", "arc.Decision", "request"),
    "comms.tasks.send_violation_email": ("violation_id", "compliance.Violation", ""),
    "comms.tasks.tell_event_changed": ("event_id", "comms.Event", ""),
    "comms.tasks.send_urgent_sms": ("notice_id", "comms.UrgentNotice", ""),
    "accounts.tasks.send_invitation": ("invitation_id", "accounts.Invitation", ""),
    "accounts.tasks.send_method_notice": ("user_id", "accounts.User", ""),
    "accounts.tasks.send_recovery_link": ("user_id", "accounts.User", ""),
    "governance.tasks.email_presidents_letter": (
        "published_id",
        "governance.PublishedLetter",
        "letter",
    ),
}
# Who made a record, in this order; a login, or a person with a login.
CREATOR_FIELDS = (
    "created_by",
    "requested_by",
    "submitted_by",
    "started_by",
    "sent_by",
    "published_by",
    "proposed_by",
    "author",
    "applicant",
    "requester",
    "recorded_by",
    "mailed_by",
    "actor",
)


def _creator_of(obj) -> int | None:
    if obj is None:
        return None
    from django.core.exceptions import FieldDoesNotExist

    if obj._meta.label == settings.AUTH_USER_MODEL:
        return obj.pk
    for name in CREATOR_FIELDS:
        try:
            field = obj._meta.get_field(name)
        except FieldDoesNotExist:
            continue
        if not field.is_relation or not field.many_to_one:
            continue
        related_id = getattr(obj, field.attname, None)
        if related_id is None:
            continue
        label = field.related_model._meta.label
        if label == settings.AUTH_USER_MODEL:
            return related_id
        if label == "community.Person":
            user_id = (
                field.related_model._base_manager.filter(pk=related_id)
                .values_list("user_id", flat=True)
                .first()
            )
            if user_id:
                return user_id
    return None


def creator_user_id(model_label: str, pk, via: str = "") -> int | None:
    """The login that created the item (the record, or the one ``via``
    points at). Never fails a send: None when unknown."""
    from django.apps import apps

    try:
        model = apps.get_model(model_label)
        obj = model._base_manager.filter(pk=int(pk)).first()
        for part in [p for p in via.split("__") if p]:
            obj = getattr(obj, part, None) if obj is not None else None
        return _creator_of(obj)
    except Exception as exc:  # a lookup never stops or misroutes a send
        logger.warning("testmail.creator_unknown", extra={"exc_type": type(exc).__name__})
        return None


def _request_user_id(request) -> int | None:
    user = getattr(request, "demo_real_user", None) or getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        return user.pk
    return None


def clicked_user_id() -> int | None:
    cause = _cause.get()
    if isinstance(cause, int):
        return cause
    if cause is not None and not isinstance(cause, JobCause):
        return _request_user_id(cause)
    return None


def item_creator_id() -> int | None:
    """The creator of the item the mail is about: ``mail_about`` first, then
    the background job's record."""
    from core.email import _about

    about = _about.get()
    if about and ":" in about:
        area, _, pk = about.partition(":")
        pk = pk.partition(".")[0]
        if area in ABOUT_ITEMS and pk.isdigit():
            label, via = ABOUT_ITEMS[area]
            found = creator_user_id(label, pk, via)
            if found:
                return found
    cause = _cause.get()
    if isinstance(cause, JobCause) and cause.task_name in TASK_ITEMS:
        kwarg, label, via = TASK_ITEMS[cause.task_name]
        pk = cause.task_kwargs.get(kwarg)
        if pk is not None:
            return creator_user_id(label, pk, via)
    return None


# --- The Testers list -------------------------------------------------------------------


def testers() -> dict:
    """Lower-cased address -> Tester row."""
    from comms.models import Tester

    return {t.email.lower(): t for t in Tester.objects.unscoped("testers: testers").all()}


def _address_of_user(user_id) -> str:
    from django.contrib.auth import get_user_model

    if not user_id:
        return ""
    email = get_user_model()._base_manager.filter(pk=user_id).values_list("email", flat=True)
    return (email.first() or "").strip().lower()


def tester_user_ids(listed: dict | None = None) -> set[int]:
    from django.contrib.auth import get_user_model

    listed = testers() if listed is None else listed
    if not listed:
        return set()
    users = get_user_model()._base_manager.filter(is_active=True)
    return {pk for pk, email in users.values_list("pk", "email") if (email or "").lower() in listed}


def holds_board_or_staff_role(user_id) -> bool:
    """Whether this login holds a board or staff role (board, manager, ARC
    reviewer, auditor, sysadmin: ``core.policy.PRIVILEGED_GROUPS``), as
    appointed. Only such a tester receives mail their click or their item
    caused for someone else (EXP-001, 0.63.0 review): a homeowner tester
    gets only mail addressed to them."""
    from django.contrib.auth import get_user_model

    from core import policy

    if not user_id:
        return False
    user = get_user_model()._base_manager.filter(pk=user_id, is_active=True).first()
    if user is None:
        return False
    from core import elevation

    if elevation.mail_held(user):
        # The elevation guard holds their role mail (D164): no role mail
        # through cause routing either (Aikido #24).
        return False
    return bool(policy.held_roles(user).groups & policy.PRIVILEGED_GROUPS)


def _causes():
    """(login id, why) for the clicking and the creating login, each only
    when it holds a board or staff role (EXP-001)."""
    out = []
    for user_id, why in ((clicked_user_id(), CLICKED), (item_creator_id(), CREATED)):
        if user_id and holds_board_or_staff_role(user_id):
            out.append((user_id, why))
    return out


def fallback() -> str:
    """EMAIL_REDIRECT_ALL_TO, or the test box's TEST_EMAIL_INBOX; "" for none."""
    from core import environment

    try:
        return (environment.email_target() or "").strip()
    except environment.TestInboxMissing:
        return ""


def route(intended, *, signin: bool | None = None) -> tuple[str, str]:
    """(the one address this message goes to, why), or ("", "") to drop it.
    Sign-in mail never goes to the tester who caused it (EXP-005)."""
    from core.email import is_signin_mail

    listed = testers()
    signin = is_signin_mail() if signin is None else signin
    # The clicking or creating tester only when they hold a board or staff
    # role; a homeowner tester gets only mail addressed to them (EXP-001).
    causes = () if signin else _causes()
    for user_id, why in causes:
        address = _address_of_user(user_id)
        if address and address in listed:
            return listed[address].email, why
    for address in intended:
        if (address or "").strip().lower() in listed:
            return listed[address.strip().lower()].email, OWN
    target = fallback()
    return (target, FALLBACK) if target else ("", "")


# --- Who it would have gone to ----------------------------------------------------------


def _one_line(text: str) -> str:
    return re.sub(r"[\r\n\t]+", " ", str(text or "")).strip()


def describe(address: str) -> str:
    """ "Name (Owner · Board)" for a portal login or person, else the address
    itself (fictional data on a test system)."""
    from django.contrib.auth import get_user_model

    from community.models import Person
    from core import navigation, people, policy

    address = (address or "").strip()
    try:
        user = get_user_model()._base_manager.filter(email__iexact=address).first()
        if user is not None:
            roles = navigation.role_labels(policy.roles_for(user))
            name = people.display_name(user)
            return _one_line(f"{name} ({' · '.join(roles)})" if roles else name)
        person = Person._base_manager.filter(email__iexact=address).first()
        if person is not None:
            return _one_line(f"{person.display_name} (no portal login)")
    except Exception as exc:  # a label never stops a send
        logger.warning("testmail.label_failed", extra={"exc_type": type(exc).__name__})
    return _one_line(address) or "an empty address"


def labels(intended) -> list[str]:
    seen, out = set(), []
    for address in intended:
        key = (address or "").strip().lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(describe(address))
    return out


def banner_text(names: list[str], why: str) -> str:
    shown = names[:50]
    lines = [BANNER_LINE, "It would have gone to:"]
    lines += [f"  - {n}" for n in shown]
    if len(names) > len(shown):
        lines.append(f"  - and {len(names) - len(shown)} more")
    lines.append(f"It came to you because {WHY.get(why, WHY[FALLBACK])}.")
    return "\n".join(lines) + "\n" + "-" * 60 + "\n\n"


def _banner_html(text: str) -> str:
    rows = html.escape(text.rstrip("-\n ")).replace("\n", "<br>")
    return (
        '<div style="border:2px solid #b91c1c;background:#fef2f2;color:#7f1d1d;'
        'padding:12px;margin:0 0 16px;font-family:sans-serif;font-size:14px">'
        f"{rows}</div>"
    )


_BODY_RE = re.compile(r"(<body[^>]*>)", re.IGNORECASE)


def _with_html_banner(content: str, banner: str) -> str:
    if _BODY_RE.search(content or ""):
        return _BODY_RE.sub(lambda m: m.group(1) + banner, content, count=1)
    return banner + (content or "")


def rewrite(message, target: str, why: str):
    """A copy of ``message`` for ``target``: the TEST subject, the banner in
    every text and HTML part, the attachments kept, no other recipient."""
    intended = list(message.recipients())
    names = labels(intended)
    banner = banner_text(names, why)
    out = copy.copy(message)
    subject = _one_line(message.subject)
    out.subject = f"{SUBJECT_PREFIX} {subject}"
    if getattr(message, "content_subtype", "plain") == "html":
        out.body = _with_html_banner(message.body or "", _banner_html(banner))
    else:
        out.body = banner + (message.body or "")
    alternatives = []
    for alt in getattr(message, "alternatives", None) or []:
        content, mimetype = alt[0], alt[1]
        if mimetype == "text/html":
            content = _with_html_banner(content, _banner_html(banner))
        alternatives.append(
            type(alt)(content, mimetype) if hasattr(alt, "_fields") else (content, mimetype)
        )
    if hasattr(message, "alternatives"):
        out.alternatives = alternatives
    out.attachments = list(getattr(message, "attachments", None) or [])
    out.extra_headers = {
        k: v
        for k, v in (getattr(message, "extra_headers", None) or {}).items()
        if k.lower() not in RECIPIENT_HEADERS
    }
    out.reply_to = portal_reply_to(message)
    return out, intended


# --- The two narrow exceptions (D-TESTMAIL-INBOX, owner 2026-12-04) --------------------------


_inbox_test: ContextVar[bool] = ContextVar("testmail_inbox_test", default=False)


@contextlib.contextmanager
def inbox_connection_test():
    """Marks a send as the association inbox's connection test. Used only by
    ``comms.inbox_reader.send_connection_test`` (a test holds that)."""
    token = _inbox_test.set(True)
    try:
        yield
    finally:
        _inbox_test.reset(token)


def portal_reply_to(message) -> list[str]:
    """The Reply-To a test system keeps: the portal's own reply address with
    a well-formed code, when it is the only one and the inbox is on; else
    none."""
    from comms import inbox

    reply_to = list(getattr(message, "reply_to", None) or [])
    if len(reply_to) != 1 or not isinstance(reply_to[0], str):
        return []
    try:
        if not inbox.feature_on():
            return []
        code = inbox.code_in(reply_to[0])
        if not code:
            return []
        local, _, domain = inbox.configured_reply_address().partition("@")
    except Exception as exc:  # never widens: on any doubt, no Reply-To
        logger.warning("testmail.reply_to_check_failed", extra={"exc_type": type(exc).__name__})
        return []
    return [f"{local}+{code}@{domain}"]


def _header(message, name: str) -> str | None:
    headers = getattr(message, "extra_headers", None) or {}
    found = [v for k, v in headers.items() if k.lower() == name.lower()]
    return found[0] if len(found) == 1 and isinstance(found[0], str) else None


def inbox_test_target(message) -> str:
    """The one inbox address the connection test's ``message`` may reach
    unredirected, or "" (every condition in the module docstring)."""
    if not _inbox_test.get():
        return ""
    try:
        from comms import inbox
        from comms.inbox_reader import TEST_BODY, TEST_HEADER, TEST_SUBJECT
        from comms.models import InboxPollState, InboxTopicAddress

        headers = getattr(message, "extra_headers", None) or {}
        if {k.lower() for k in headers} != {TEST_HEADER.lower()}:
            return ""
        token = _header(message, TEST_HEADER)
        expected = InboxPollState.get().test_token or ""
        if not (token and expected and secrets.compare_digest(token, expected)):
            return ""
        to = list(message.to or [])
        if len(to) != 1 or message.cc or message.bcc or message.reply_to:
            return ""
        if message.subject != TEST_SUBJECT or message.body != TEST_BODY:
            return ""
        if getattr(message, "content_subtype", "plain") != "plain":
            return ""
        if getattr(message, "attachments", None) or getattr(message, "alternatives", None):
            return ""
        local, _, domain = inbox.configured_reply_address().partition("@")
        if not (local and domain) or not isinstance(to[0], str):
            return ""
        address = inbox.normalize_address(to[0])
        got_local, at, got_domain = address.partition("@")
        if not at or got_domain != domain:
            return ""
        head, plus, code = got_local.partition("+")
        if plus:
            ok = head == local and bool(inbox.CODE_RE.match(code))
        else:
            ok = InboxTopicAddress.objects.filter(active=True, local_part=got_local).exists()
        return f"{got_local}@{domain}" if ok else ""
    except Exception as exc:  # never widens: on any doubt, the normal routing
        logger.warning("testmail.inbox_test_check_failed", extra={"exc_type": type(exc).__name__})
        return ""


class TestersOnlyBackend(RedirectingBackend):
    """The email choke point of a test system (module docstring)."""

    def _send(self, email_messages):
        if not active():  # never reached with production settings; a second guard
            return super()._send(email_messages)
        # The elevation guard first (D164), as the normal backend does: role
        # mail for a login whose role's powers are held off becomes its notice;
        # then the tester routing below decides where what is left goes.
        from core import elevation
        from core.email import _kind_of

        email_messages = elevation.guard_messages(list(email_messages), _kind_of)
        listed = set(testers())
        allowed = listed | ({fallback().lower()} - {""})
        ready, dropped, inbox_tests = [], 0, 0
        for message in email_messages:
            if not message.recipients():
                continue
            inbox_target = inbox_test_target(message)
            if inbox_target:  # D-TESTMAIL-INBOX: the connection test, unredirected
                tagged = self._inbox_test_copy(message, inbox_target)
                if tagged is not None:
                    inbox_tests += 1
                    ready.append(tagged)
                    continue
            target, why = route(message.recipients())
            if not target or target.lower() not in allowed:
                dropped += 1
                continue
            rewritten, intended = rewrite(message, target, why)
            try:
                tagged = tag(rewritten)
            except Exception as exc:  # a missing token never stops an email
                logger.warning("email.not_tagged", extra={"exc_type": type(exc).__name__})
                tagged = rewritten
            tagged.portal_intended = intended
            tagged.portal_subject = str(message.subject or "")
            tagged.to, tagged.cc, tagged.bcc = [target], [], []
            tagged.reply_to = portal_reply_to(message)
            # The last word: nothing but the one allowed address is handed on.
            if {a.lower() for a in tagged.recipients()} - allowed:
                dropped += 1
                continue
            ready.append(tagged)
        if dropped:
            logger.warning("testmail.dropped", extra={"count": dropped})
        if inbox_tests:
            logger.info("testmail.inbox_test_sent", extra={"count": inbox_tests})
        if not ready:
            return 0
        return self._send_and_record(ready)

    @staticmethod
    def _inbox_test_copy(message, target: str):
        """The connection test's message, tagged, to ``target`` alone."""
        try:
            tagged = tag(message)
        except Exception as exc:  # a missing token never stops an email
            logger.warning("email.not_tagged", extra={"exc_type": type(exc).__name__})
            tagged = copy.copy(message)
        tagged.to, tagged.cc, tagged.bcc, tagged.reply_to = [target], [], [], []
        tagged.portal_intended = [target]
        if [a.lower() for a in tagged.recipients()] != [target]:
            return None
        return tagged


# --- Push and texts ---------------------------------------------------------------------


def push_user_ids(user_ids) -> list[int]:
    """Who gets a push on a test system: the testers among ``user_ids``;
    if anyone else was meant, the tester who caused it too."""
    wanted = {int(u) for u in user_ids}
    listed = testers()
    allowed = tester_user_ids(listed)
    out = wanted & allowed
    if wanted - allowed:
        for user_id, _why in _causes():
            if user_id in allowed:
                out.add(user_id)
                break
    if len(out) < len(wanted):
        logger.info("testmail.push_redirected", extra={"count": len(wanted) - len(out & wanted)})
    return sorted(out)


def only_testers(user_ids) -> list[int]:
    """The worker's last check before a push leaves: testers' logins only."""
    allowed = tester_user_ids()
    return sorted({int(u) for u in user_ids} & allowed)


def sms_target(number: str) -> str:
    """The one number a text goes to on a test system, or "" (none)."""
    from comms.sms import normalize_number

    listed = testers()
    phones = {t.phone for t in listed.values() if t.phone}
    for user_id, _why in _causes():
        address = _address_of_user(user_id)
        if address in listed and listed[address].phone:
            return listed[address].phone
    try:
        own = normalize_number(number)
    except Exception:
        own = ""
    if own and own in phones:
        return own
    from comms import testphone

    return testphone.number()  # "" on the live portal, whatever is saved


def any_phone() -> bool:
    """Whether this test system has any phone it may text."""
    from comms import testphone

    return any(t.phone for t in testers().values()) or bool(testphone.number())


def wrap_sms(inner):
    from dataclasses import replace

    from comms.sms import SendResult, SmsProvider

    class TestersSmsProvider(SmsProvider):
        """Texts on a test system: to a tester's phone only, marked TEST."""

        def __init__(self):
            self.inner = inner
            self.name = inner.name
            self.available = inner.available

        def send(self, to: str, body: str) -> SendResult:
            target = sms_target(to)
            if not target:
                logger.info("testmail.sms_dropped", extra={"count": 1})
                return SendResult(ok=False, reason="no_test_phone")
            result = self.inner.send(target, "[TEST] " + body)
            return replace(result, redirected=target != to)

        def refusal(self, ref: str) -> str | None:
            return self.inner.refusal(ref)

    return TestersSmsProvider()


# --- The Testers page's service ---------------------------------------------------------


PHONE_WORDS = "Enter a cell number like 610-555-0123, or leave it empty."


class TesterError(Exception):
    """A refusal; the message is safe to show."""


def _audit(action, actor, request, **metadata):
    from audit.services import record_event

    record_event(action, actor=actor, request=request, metadata=metadata)


def _refuse(actor, request):
    from core import demo_mode, policy

    if not active():
        raise TesterError("Testers exist only on test systems.")
    policy.require(actor, "testers.manage")
    if demo_mode.switched(request):
        raise TesterError(demo_mode.SWITCHED_MESSAGE)


def add(*, actor, request, email: str, label: str = "", phone: str = ""):
    """The sysadmin's typed entry on the Testers page."""
    _refuse(actor, request)
    return _insert(actor, request, email=email, label=label, phone=phone)


def _typed_phone(phone: str) -> str:
    from comms.sms import normalize_number

    if not (phone or "").strip():
        return ""
    try:
        number = normalize_number(phone)
    except Exception as exc:
        raise TesterError(PHONE_WORDS) from exc
    if not number:
        raise TesterError(PHONE_WORDS)
    return number


def set_phone(*, actor, request, tester_id, phone: str) -> bool:
    """The phone of a tester already on the list (owner 2027-01-02). True when one is set."""
    from comms.models import Tester

    _refuse(actor, request)
    number = _typed_phone(phone)
    rows = Tester.objects.unscoped("phone: testers").filter(pk=int(tester_id or 0))
    if not rows.update(phone=number):
        raise TesterError("That tester is no longer on the list.")
    _audit("testers.phone_changed", actor, request, set=bool(number))
    return bool(number)


def _insert(actor, request, *, email: str, label: str = "", phone: str = "", person=None):
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    from comms.models import Tester

    email = (email or "").strip()
    try:
        validate_email(email)
    except ValidationError as exc:
        raise TesterError("Enter a valid email address.") from exc
    if Tester.objects.unscoped("insert: testers").filter(email__iexact=email).exists():
        raise TesterError("That address is already on the list.")
    if Tester.objects.unscoped("insert: testers").count() >= MAX_TESTERS:
        raise TesterError(f"The list holds at most {MAX_TESTERS} testers.")
    number = _typed_phone(phone)
    row = Tester.objects.unscoped("insert: testers").create(
        email=email.lower(),
        label=_one_line(label)[:80],
        phone=number,
        added_by=actor,
        from_people=person is not None,
        person=person,
    )
    _audit(
        "testers.added", actor, request, count=Tester.objects.unscoped("insert: testers").count()
    )
    return row


# --- Add as tester from a person's page (D163 addendum, owner 2026-12-02) ----------------


def person_address(person) -> str:
    """The address a person's mail is matched by: their login's email when
    they have a login, else the email on their record."""
    user = person.user if person.user_id else None
    return ((user.email if user is not None else "") or person.email or "").strip()


def tester_for(person):
    """The Testers row for this person, or None (always None off test systems)."""
    from comms.models import Tester

    if not active():
        return None
    address = person_address(person)
    return (
        Tester.objects.unscoped("tester for: testers").filter(email__iexact=address).first()
        if address
        else None
    )


def phone_of(actor, person) -> str:
    """The number for a tester added from People: the one they confirmed for
    texts, else the cell phone on their record, else a phone there with no
    kind; never one marked home or work. Before they are a tester nobody can
    confirm a number here: the code would not reach them (owner 2027-01-02)."""
    from comms.sms import normalize_number
    from community.models import ContactMethod, ContactMethodKind, ContactProfile, PhoneType

    profile = ContactProfile.objects.for_user(actor).filter(person=person).first()
    listed = list(
        ContactMethod.objects.for_user(actor)
        .filter(person=person, kind=ContactMethodKind.PHONE, phone_type__in=[PhoneType.MOBILE, ""])
        .order_by("id")
    )
    listed.sort(key=lambda m: m.phone_type != PhoneType.MOBILE)
    for value in [profile.sms_number if profile else "", *(m.value for m in listed)]:
        try:
            number = normalize_number(value) if value else ""
        except Exception:
            number = ""  # an unusable stored number: try the next
        if number:
            return number
    return ""


def add_person(*, actor, request, person_id):
    """A board member adds someone from People to the Testers list. The
    email (login, else record) and the phone for texts
    (:func:`phone_of`) are read here, through the actor's
    scoped querysets, never taken from the browser; the label is the name
    shown. Audited like a typed entry, by count only."""
    from community.models import Person
    from core import demo_mode, policy

    if not active():
        raise TesterError("Testers exist only on test systems.")
    policy.require(actor, "testers.add_person")
    if demo_mode.switched(request):
        raise TesterError(demo_mode.SWITCHED_MESSAGE)
    person = Person.objects.for_user(actor).filter(pk=person_id).select_related("user").first()
    if person is None:
        raise TesterError("That person is not in People.")
    email = person_address(person)
    if not email:
        raise TesterError(
            "They have no email address, so they can't be a tester. Add one to their record first."
        )
    if tester_for(person) is not None:
        raise TesterError("They are already on the Testers list.")
    return _insert(
        actor,
        request,
        email=email,
        label=person.display_name,
        phone=phone_of(actor, person),
        person=person,
    )


def remove(*, actor, request, tester_id) -> None:
    from comms.models import Tester

    _refuse(actor, request)
    deleted, _ = Tester.objects.unscoped("remove: testers").filter(pk=tester_id).delete()
    if not deleted:
        raise TesterError("That tester is no longer on the list.")
    _audit(
        "testers.removed", actor, request, count=Tester.objects.unscoped("remove: testers").count()
    )


def summary() -> dict:
    """For the setup wizard and System status (no addresses)."""
    from comms.models import Tester

    on = active()
    return {
        "active": on,
        "count": Tester.objects.unscoped("summary: testers").count() if on else 0,
        "fallback": bool(fallback()) if on else False,
    }
