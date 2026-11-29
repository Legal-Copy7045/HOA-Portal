"""The two server tasks of the test box (D132), and who may start them.

Production: "Send a masked copy to test". A sysadmin asks for it (a fresh
passkey or authenticator check), a board member who did not ask approves it
(a fresh check too; never their own request, D65), and only then is the
``send_test_copy`` server task queued, in the requester's name. The board is
emailed at the request and at the decision. The VM agent then restores the
newest backup into a temporary database, masks it there (core/maskcopy.py),
dumps, encrypts it to the test box's public key, uploads it under
``test-copies/`` and deletes the temporary database
(infra/poc/send-test-copy.sh). Nothing unmasked leaves the server.

The test box: "Refresh from production copy". A sysadmin with a fresh check;
only with ENVIRONMENT=test. The agent downloads the newest copy, checks
production's signature, decrypts it with the test box's own key, empties the
database, loads it, and makes a one-time sign-in link for a new test operator
sysadmin, emailed to the test inbox (infra/poc/refresh-test-copy.sh,
``manage.py testcopy_finish``).

MASKCOPY-HOOK: the request/approval here is the narrow, local version of the
shared host-task approvals (core/agent_seal.py on b-browser-ops). When those
land, ``request_send`` / ``decide`` become one of them and this module keeps
only the checks.
"""

from __future__ import annotations

import datetime
import re

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from core import environment, host_tasks, policy
from core.models import HostTask, TestCopyDecision, TestCopyRequest

REQUEST_HOURS = 24
SEND_CONFIRM_TEXT = (
    "The server restores the newest backup into a temporary database on this server, "
    "replaces every person, address, phone, email and typed text there with fictional "
    "ones, removes payment tokens, bank links, service keys, sessions and sign-in "
    "factors, keeps amounts, dates, balances, votes counts and states, and refuses to go "
    "on if any real name or address is left. The masked copy is encrypted to the test "
    "box's key and put in the backup bucket under test-copies/; the temporary database "
    "is deleted. The live portal is not changed and stays up."
)
REFRESH_CONFIRM_TEXT = (
    "Everything in this test box is replaced by the newest masked copy of production: "
    "every login here ends, and Keys and connections entries made here are gone (keep "
    "this box's keys in its .env). A one-time sign-in link for a new test operator "
    "sysadmin is emailed to the test inbox. The portal is unavailable for a few minutes."
)


class TestCopyRefused(Exception):
    """Shown to the person as is."""


def _fresh(request) -> None:
    from core import fresh_mfa

    if request is None or not fresh_mfa.is_fresh(request):
        raise TestCopyRefused(
            "Confirm it's you with your passkey or authenticator app first (within 5 minutes)."
        )


def send_ready() -> str:
    """Why production cannot send a copy now, or ""."""
    from core import testcopy

    if environment.is_test():
        return "This is the test box: copies are sent from production."
    if not settings.BACKUP_S3_BUCKET:
        return "No backup bucket is set up (the copy travels through it)."
    if not testcopy.configured_box_key():
        return "Paste the test box's public key on Keys and connections first."
    if not settings.MASKCOPY_SIGNING_SEED:
        return "The server's copy-signing key is missing (start-portal.sh makes it)."
    return ""


def refresh_ready() -> str:
    from core import testcopy

    if not environment.is_test():
        return "Only the test box (ENVIRONMENT=test) loads a production copy."
    if not settings.BACKUP_S3_BUCKET:
        return "No backup bucket is set up (the copy travels through it)."
    if not settings.TEST_COPY_SEED:
        return "This test box's key is missing (start-portal.sh makes it)."
    if not testcopy.configured_production_key():
        return "Set production's copy-signing key first (Keys and connections or .env)."
    if not (settings.TEST_EMAIL_INBOX or "").strip():
        return "Set TEST_EMAIL_INBOX first: the operator's sign-in link is emailed there."
    return ""


def open_request() -> TestCopyRequest | None:
    now = timezone.now()
    return (
        TestCopyRequest.objects.filter(expires_at__gt=now, decisions__isnull=True)
        .select_related("requested_by")
        .first()
    )


def request_send(actor, *, request=None) -> TestCopyRequest:
    """A sysadmin asks for a masked copy to be sent (production only)."""
    from audit.services import record_event
    from core import demo_mode

    demo_mode.refuse_switched(request, error=TestCopyRefused)
    policy.require(actor, "system.run_task")
    _fresh(request)
    problem = send_ready()
    if problem:
        raise TestCopyRefused(problem)
    if open_request() is not None:
        raise TestCopyRefused("A request is already waiting for a board member.")
    now = timezone.now()
    with transaction.atomic():
        row = TestCopyRequest.objects.create(
            requested_by=actor,
            requested_at=now,
            expires_at=now + datetime.timedelta(hours=REQUEST_HOURS),
        )
        record_event(
            "testcopy.requested", actor=actor, request=request, metadata={"request_id": row.pk}
        )
    transaction.on_commit(lambda: _tell_board(row, "requested"))
    return row


def decide(actor, row: TestCopyRequest, decision: str, *, request=None) -> TestCopyDecision:
    """A board member approves or refuses, or the requester cancels. An
    approval queues the server task in the requester's name."""
    from audit.services import record_event
    from core import conflicts, demo_mode

    demo_mode.refuse_switched(request, error=TestCopyRefused)
    if decision not in TestCopyDecision.Decision.values:
        raise TestCopyRefused("Unknown decision.")
    if row.decisions.exists():
        raise TestCopyRefused("This request has already been decided.")
    if row.expires_at <= timezone.now():
        raise TestCopyRefused("This request has lapsed; ask again.")
    if decision == TestCopyDecision.Decision.CANCEL:
        if getattr(actor, "pk", None) != row.requested_by_id:
            raise TestCopyRefused("Only the sysadmin who asked can cancel it.")
    else:
        policy.require(actor, "system.approve_test_copy")
        # Audited as an own-matter refusal (D65), then refused.
        conflicts.refuse(
            actor,
            row,
            area="test_copy",
            action=decision,
            request=request,
            error=TestCopyRefused,
            message="You asked for this copy, so another board member decides.",
        )
        if getattr(actor, "pk", None) == row.requested_by_id:
            raise TestCopyRefused("You asked for this copy, so another board member decides.")
        _fresh(request)
    task = None
    if decision == TestCopyDecision.Decision.APPROVE:
        problem = send_ready()
        if problem:
            raise TestCopyRefused(problem)
        if host_tasks.current() is not None:
            raise TestCopyRefused("Another server task is running; approve once it has finished.")
    try:
        with transaction.atomic():
            if decision == TestCopyDecision.Decision.APPROVE:
                task = HostTask.objects.create(
                    kind=HostTask.Kind.SEND_TEST_COPY,
                    requested_by=row.requested_by,
                    requested_by_user_id=row.requested_by_id,
                )
                record_event(
                    "system.task_requested",
                    actor=row.requested_by,
                    request=None,
                    metadata={"kind": HostTask.Kind.SEND_TEST_COPY},
                )
            made = TestCopyDecision.objects.create(
                request=row, decision=decision, by=actor, task=task
            )
            record_event(
                "testcopy.decided",
                actor=actor,
                request=request,
                metadata={
                    "request_id": row.pk,
                    "decision": decision,
                    "task_id": task.pk if task else None,
                },
            )
    except IntegrityError as exc:
        raise TestCopyRefused(
            "Another server task or decision got in first. Reload the page."
        ) from exc
    transaction.on_commit(lambda: _tell_board(row, decision, by=actor))
    return made


def request_refresh(actor, *, request=None, confirmation: str = "") -> HostTask:
    """The test box: a sysadmin asks for the newest production copy."""
    from core import demo_mode

    demo_mode.refuse_switched(request, error=TestCopyRefused)
    policy.require(actor, "system.run_task")
    _fresh(request)
    problem = refresh_ready()
    if problem:
        raise TestCopyRefused(problem)
    if confirmation != host_tasks.REFRESH_WORD:
        raise TestCopyRefused(f"Type {host_tasks.REFRESH_WORD} in capitals to confirm.")
    try:
        return host_tasks.request_task(
            actor, HostTask.Kind.REFRESH_TEST_COPY, request=request, confirmation=confirmation
        )
    except host_tasks.HostTaskRefused as exc:
        raise TestCopyRefused(str(exc)) from exc


def recent(limit: int = 10) -> list[TestCopyRequest]:
    return list(
        TestCopyRequest.objects.select_related("requested_by")
        .prefetch_related("decisions__by")
        .order_by("-requested_at", "-id")[:limit]
    )


def board_items(user) -> list[TestCopyRequest]:
    """Requests this board member could decide (for the page)."""
    row = open_request()
    if row is None or not policy.can(user, "system.approve_test_copy"):
        return []
    return [] if row.requested_by_id == getattr(user, "pk", None) else [row]


def _tell_board(row: TestCopyRequest, what: str, by=None) -> int:
    from core import task_mail
    from core.credentials import _name

    words = {
        "requested": "asked for a masked copy of the portal to be sent to the test box",
        "approve": "approved sending the masked copy to the test box; the server starts it now",
        "reject": "refused sending the masked copy to the test box",
        "cancel": "cancelled the request for a masked copy to the test box",
    }[what]
    who = _name(row.requested_by if what == "requested" else by)
    lines = [f"{who} {words}.", ""]
    if what == "requested":
        lines += [
            "A board member other than the requester approves it on Server tasks, Test box, "
            "with their passkey or authenticator app. It lapses after "
            f"{REQUEST_HOURS} hours.",
            "",
            SEND_CONFIRM_TEXT,
            "",
        ]
    lines += [f"Details: {task_mail._url('test_copy')}", "", "-- ", settings.SITE_NAME]
    subject = f"[{settings.SITE_NAME}] Test box copy: {what if what != 'approve' else 'approved'}"
    return task_mail._send(
        [task_mail._active_email(row.requested_by), *task_mail._sysadmins(), *task_mail._board()],
        subject,
        "\n".join(lines),
    )


OPERATOR_NAME = "Test operator (test box)"


def finish_load(*, stamp: str, release: str = "", storage=None) -> dict:
    """The test box, right after a copy was loaded and migrated (run by
    ``manage.py testcopy_finish`` from refresh-test-copy.sh): placeholder
    files for every file the copy names, and a one-time sign-in link for a
    new test operator sysadmin, emailed to the test inbox (every login in the
    copy has no password or second factor: MFA authenticators were removed).
    Test box only. Audited by ids and the copy's stamp."""
    from accounts import services as accounts
    from audit.models import Channel
    from audit.services import record_event
    from community import services as community
    from community.models import Role, today
    from core import maskcopy, testcopy
    from core.models import TestCopyState

    if not environment.is_test():
        raise TestCopyRefused("Refusing: only the test box (ENVIRONMENT=test) loads copies.")
    if not testcopy.STAMP_RE.fullmatch(stamp or ""):
        raise TestCopyRefused("Bad copy stamp.")
    inbox = (settings.TEST_EMAIL_INBOX or "").strip()
    if not inbox:
        raise TestCopyRefused("TEST_EMAIL_INBOX is not set: the sign-in link has nowhere to go.")
    files = maskcopy.write_placeholders(storage)
    with transaction.atomic():
        person = community.record_person(
            display_name=OPERATOR_NAME, email=inbox, actor=policy.SYSTEM
        )
        community._record_role(
            person=person,
            role=Role.SYSADMIN,
            start_date=today(),
            appointed_by="",
            citation="test box refresh (D132)",
            actor=policy.SYSTEM,
            request=None,
        )
        # Emailed by the worker; the email goes to the test inbox like all mail here.
        accounts.create_invitation(person=person, actor=policy.SYSTEM, send_email=True)
        now = timezone.now()
        state = TestCopyState.get()
        state.loaded_at = now
        state.loaded_stamp = stamp
        state.loaded_release = re.sub(r"[^0-9a-z.-]", "", release or "")[:40]
        state.operator_link_at = now
        state.save()
        record_event(
            "testcopy.loaded",
            channel=Channel.CLI,
            metadata={"stamp": stamp, "release": state.loaded_release},
        )
        record_event(
            "testcopy.operator_link", channel=Channel.CLI, metadata={"person_id": person.pk}
        )
    return {"files": files, "person_id": person.pk}
