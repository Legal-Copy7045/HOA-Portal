"""A sign-in code or password reset asked for by someone not signed in, sent after the answer.

The pages say the same whether the address has a login or not, but an address with one used
to wait for the mail service, and only it failed while that was down: enough to tell which
addresses have a login (catch-up #407). The email is made in the request and handed over by
a few threads of this process, so the code or link is stored nowhere on its way. A failure
is noted like any other (``core.email``). The pages say to everyone that email is having
trouble (``trouble``) by the portal's other mail alone: a code asked for never changes them.
"""

from __future__ import annotations

import contextvars
import datetime
import logging
from concurrent.futures import ThreadPoolExecutor
from functools import cache as once

from django.conf import settings
from django.db import connections, transaction

logger = logging.getLogger(__name__)

PREFIXES = frozenset({"account/email/login_code", "account/email/password_reset_key"})
TROUBLE_FOR = datetime.timedelta(minutes=30)


@once
def _pool() -> ThreadPoolExecutor:
    """Made at the first email: threads of a process do not survive gunicorn's fork."""
    return ThreadPoolExecutor(max_workers=4, thread_name_prefix="signin-mail")


def _hand_over(message) -> None:
    from core.email import EmailUnavailable, signin_mail

    try:
        with signin_mail():
            message.send()
    except EmailUnavailable:
        pass  # noted by the backend already
    except Exception:
        # No traceback: it could carry the address or the code.
        logger.warning("accounts.signin_mail_failed", exc_info=False)


def _in_a_thread(message) -> None:
    try:
        _hand_over(message)
    finally:
        connections.close_all()


def send(message) -> None:
    """Hand ``message`` over once the request's changes are saved, without waiting."""
    if settings.SIGNIN_MAIL_INLINE:
        _hand_over(message)
        return
    context = contextvars.copy_context()
    transaction.on_commit(lambda: _pool().submit(context.run, _in_a_thread, message))


def trouble() -> bool:
    """The portal's last email that was no sign-in mail failed within the last half hour."""
    from django.core.cache import cache
    from django.utils import timezone

    from core.email import TROUBLE_CACHE_KEY

    failed = cache.get(TROUBLE_CACHE_KEY)
    if not failed:
        return False
    return timezone.now() - datetime.datetime.fromisoformat(failed) < TROUBLE_FOR
