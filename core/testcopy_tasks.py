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

Both are guarded server tasks of the D136 kind (``core/guarded_tasks.py``):
the request, the board member's approval (``HostTaskDecision``, append-only,
``core.conflicts``, a fresh second factor, 48 hours or it lapses, taken alone
only while nobody else could approve or in setup mode), the board's email
and the audit all come from ``core.browser_ops``; the VM agent checks the
approval again before it runs ``send_test_copy``. This module keeps only
the checks and the test box's finishing step.
"""

from __future__ import annotations

import re

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import environment, policy
from core.models import HostTask

KINDS = (HostTask.Kind.SEND_TEST_COPY, HostTask.Kind.REFRESH_TEST_COPY)


def _bucket() -> str:
    from core import offsite

    return offsite.bucket()


class TestCopyRefused(Exception):
    """Shown to the person as is."""


def _worker_published(field: str) -> bool:
    """The worker published the public half of this server's own key: the
    private seed is on the worker only, so the web server asks this instead."""
    from core.models import TestCopyState

    return bool(TestCopyState.objects.filter(pk=1).values_list(field, flat=True).first())


def send_ready() -> str:
    """Why production cannot send a copy now, or ""."""
    from core import testcopy

    if environment.is_test():
        return "This is the test box: copies are sent from production."
    if not _bucket():
        return "No backup bucket is set up (the copy travels through it)."
    if not testcopy.configured_box_key():
        return "Paste the test box's public key on Keys and connections first."
    if not _worker_published("production_public_key"):
        return "The server's copy-signing key is missing (made when the portal starts)."
    return ""


def refresh_ready() -> str:
    from core import testcopy

    if not environment.is_test():
        return "Only the test box (ENVIRONMENT=test) loads a production copy."
    if not _bucket():
        return "No backup bucket is set up (the copy travels through it)."
    if not _worker_published("box_public_key"):
        return "This test box's key is not here yet: it appears within 15 minutes of a start."
    if not testcopy.configured_production_key():
        return "Set production's copy-signing key first (on Keys and connections)."
    if not (settings.TEST_EMAIL_INBOX or "").strip():
        return "Set TEST_EMAIL_INBOX first: the operator's sign-in link is emailed there."
    return ""


def request_send(actor, *, request=None, confirmation: str = "") -> HostTask:
    """A sysadmin asks for a masked copy to be sent (production only); it
    waits for a board member who did not ask (D136)."""
    from core import browser_ops

    return browser_ops.request(
        actor, HostTask.Kind.SEND_TEST_COPY, request=request, confirmation=confirmation
    )


def request_refresh(actor, *, request=None, confirmation: str = "") -> HostTask:
    """The test box: a sysadmin asks for the newest production copy."""
    from core import browser_ops

    return browser_ops.request(
        actor, HostTask.Kind.REFRESH_TEST_COPY, request=request, confirmation=confirmation
    )


def recent(limit: int = 10) -> list[HostTask]:
    return list(HostTask.objects.filter(kind__in=KINDS).select_related("requested_by")[:limit])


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
    # The copy came with production's row: this box's own key shows at once.
    testcopy.publish_keys_and_heartbeat()
    return {"files": files, "person_id": person.pk}
