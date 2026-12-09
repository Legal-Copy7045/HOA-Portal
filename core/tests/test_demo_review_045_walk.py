"""Demo mode (D97, review fixes of 0.45.0, EXP-001 / BUG-001 / SEC-001): every
URL in the project is refused to the demo sysadmin persona when it is an
operations page, and no operations permission is ever granted while switched.

Moved out of core/tests/test_demo_review_045.py (0.86.0), where it was one walk
over every URL of about 227 s on the owner's PC: here it is one test per URL
name (listed at collection time, ``NAMES``), so pytest-xdist spreads it over
its workers. Each test does for its URL what the walk did: open it as the real
sysadmin (not switched) to find whether it checks an operations permission,
then switched to the sysadmin persona open it with GET and POST: refused (403)
when it is under /ops/ or was found to check one, and no operations
permission granted. The people are made once per worker for the module inside
a transaction rolled back at its end (``people``), each test in its own
savepoint, as core/tests/test_mode_switch_sweep.py does;
``test_the_walk_has_its_urls`` keeps the list from shrinking unnoticed.
"""

from __future__ import annotations

import pytest
from django.db import transaction
from django.test import override_settings

from core import demo_mode, policy
from core.models import HostTask
from core.tests.test_demo_review_045 import SWITCH, WALK_SKIP, _fresh, _path_for

pytestmark = pytest.mark.django_db

SETTINGS = {"SEED_DEMO_ALLOWED": True, "DEPLOYMENT_STAGE": "poc"}
# Pages that check an operations permission: each must be found as one.
KNOWN_OPS = ("system_status", "server_tasks", "backup_restore", "keys_connections")


def _names() -> list[str]:
    from django.urls import get_resolver

    return sorted(
        name
        for name in get_resolver().reverse_dict
        if isinstance(name, str) and name not in WALK_SKIP and _path_for(name) is not None
    )


NAMES = _names()


@pytest.fixture(scope="module")
def people(django_db_setup, django_db_blocker):
    """The people of test_demo_review_045's ``w``, made once for the module."""
    from core.tests import test_demo_review_045 as review

    with django_db_blocker.unblock(), override_settings(**SETTINGS):
        atomic = transaction.atomic()
        atomic.__enter__()
        try:
            yield review.make_people()
        finally:
            transaction.set_rollback(True)
            atomic.__exit__(None, None, None)


@pytest.fixture
def w(people, db, settings):
    for key, value in SETTINGS.items():
        setattr(settings, key, value)
    return people


def test_the_walk_has_its_urls():
    assert len(NAMES) > 300  # the walk really covers the project
    assert set(KNOWN_OPS) <= set(NAMES)
    assert len(NAMES) == len(set(NAMES))


@pytest.mark.parametrize("name", NAMES)
def test_every_operations_url_is_refused_while_switched(client, w, monkeypatch, name):
    path = _path_for(name)
    checked: list[tuple[str, bool]] = []
    # can() and require() both decide in policy._check (D170: require
    # also reports the board permissions' fallback), so the spy sits there.
    real_check = policy._check
    watched = {w["real_sysadmin"].pk, w["p_sysadmin"].pk}

    def spy(user, action, on=None, **kwargs):
        found = real_check(user, action, on, **kwargs)
        # The real sysadmin's visit, then the persona's; the real board member's
        # own pages while switched (switching, re-authentication) are theirs.
        if getattr(user, "pk", None) in watched and policy.refused_while_switched(action):
            checked.append((action, found[0]))
        return found

    monkeypatch.setattr(policy, "_check", spy)

    client.force_login(w["real_sysadmin"])
    _fresh(client)
    client.get(path)
    needs_ops = any(ok for _action, ok in checked)
    if name in KNOWN_OPS:
        assert needs_ops, f"{name} no longer checks an operations permission"

    client.force_login(w["board"])
    assert client.post(SWITCH, {"persona": w["p_sysadmin"].pk}).status_code == 302
    _fresh(client)
    client.raise_request_exception = False
    leaks = []
    for method in ("get", "post"):
        checked.clear()
        response = getattr(client, method)(path, {})
        if any(ok for _action, ok in checked):
            leaks.append(f"{method} {path}: an operations permission was granted")
        # The real user's own pages (switching, signing out, their own
        # re-authentication) run as the real user by design (D24); the
        # permission check above still covers them.
        must_refuse = (
            path.startswith("/ops/") or needs_ops
        ) and name not in demo_mode.REAL_USER_URL_NAMES
        if must_refuse and response.status_code != 403:
            leaks.append(f"{method} {path} ({name}): {response.status_code}, not 403")
    # Still switched (no page above ended the switch).
    assert demo_mode.SESSION_KEY in client.session, name
    assert not leaks, "\n".join(leaks)
    assert not HostTask.objects.exists()
