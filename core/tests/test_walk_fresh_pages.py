"""The walkthrough's list of pages that must ask for a fresh second factor on opening
(regression/walkthrough.js ``REAUTH_EXPECTED``) matches the views, both ways (0.96).

D168 (owner 2026-12-01) took the fresh check off routine server tasks: their pages open
for a signed-in sysadmin and ask only when something is changed. The walk's list still
named every /ops/tasks/ page, so each night reported 15 "should ask for a fresh check but
opened without one" failures on pages that were right. The list now names exactly the
pages that ask on opening; a routine page that started asking, or a listed page that
stopped asking, fails here before it reaches the walk.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
from allauth.mfa.models import Authenticator

from community.models import Role
from community.tests.factories import make_member

pytestmark = pytest.mark.django_db

WALK = Path(__file__).resolve().parents[2] / "regression" / "walkthrough.js"
REAUTH = "/accounts/2fa/reauthenticate/"

# D168's routine pages: open without a fresh check (sysadmin).
ROUTINE = [
    "/ops/",  # D-SYSADMIN: the dashboard and its area pages
    "/ops/area/backups/",
    "/ops/area/secrets/",
    "/ops/tasks/back-up-now/",
    "/ops/tasks/dr-test/",
    "/ops/tasks/schedule/",
    "/ops/tasks/file-store/",
    "/ops/status/repair/",
    "/ops/status/keys/",
]
# Pages that ask on opening (D168's fresh-checked list): the recovery kit, server secrets,
# restoring from a backup, a key's own page, changing the sign-in email, typing where
# logins are kept.
ASKS = [
    "/ops/tasks/recovery-kit/",
    "/ops/tasks/secret/rotate_secret_key/",
    "/ops/tasks/restore/",
    "/ops/status/keys/stripe/",
    "/account/sign-in-email/",
    "/ops/emergency-sheet/where/",
]


def _expected() -> list[re.Pattern]:
    js = WALK.read_text(encoding="utf-8")
    m = re.search(r"const REAUTH_EXPECTED = \[(.*?)\];", js, re.S)
    assert m, "REAUTH_EXPECTED not found in walkthrough.js"
    sources = re.findall(r"/(\^.*?)/(?=\s*,|\s*$)", m.group(1))
    assert sources, m.group(1)
    return [re.compile(s.replace("\\/", "/")) for s in sources]


def _listed(path: str) -> bool:
    return any(p.search(path) for p in _expected())


@pytest.fixture
def admin(client):
    user = make_member(roles=[Role.SYSADMIN], board=True)
    Authenticator.objects.get_or_create(
        user=user, type=Authenticator.Type.TOTP, defaults={"data": {}}
    )
    client.force_login(user)
    # Signed in with the app, long enough ago that no check is fresh.
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time() - 24 * 3600}
    ]
    session.save()
    return user


@pytest.mark.parametrize("path", ROUTINE)
def test_a_routine_page_opens_without_a_fresh_check_and_the_walk_expects_it_to(client, admin, path):
    response = client.get(path)
    assert response.status_code == 200, (path, response.status_code, response.get("Location"))
    assert not _listed(path), f"{path} opens without a fresh check (D168) but the walk expects one"


@pytest.mark.parametrize("path", ASKS)
def test_a_page_that_asks_on_opening_is_on_the_walks_list(client, admin, path):
    response = client.get(path)
    assert response.status_code == 302 and REAUTH in response["Location"], (
        path,
        response.status_code,
        response.get("Location"),
    )
    assert _listed(path), f"{path} asks for a fresh check but the walk does not expect it"


def _secret_kinds(fresh: bool) -> list[str]:
    from core import browser_ops

    return sorted(
        kind
        for kind, spec in browser_ops.GUARDED.items()
        if browser_ops.page_for(kind) == "server_secret" and bool(spec.fresh) == fresh
    )


def test_every_server_secret_page_is_listed_exactly_when_it_asks():
    """Built from the task registry's fresh flag (0.96.0 review SEC-001): a
    server secret asks on opening, the extra tunnel connectors do not."""
    asking, routine = _secret_kinds(True), _secret_kinds(False)
    assert asking and "tunnel_orphans" in routine
    for kind in asking:
        assert _listed(f"/ops/tasks/secret/{kind}/"), kind
    for kind in routine:
        assert not _listed(f"/ops/tasks/secret/{kind}/"), kind


def test_the_routine_secret_pages_open_without_a_fresh_check(client, admin):
    for kind in _secret_kinds(False):
        response = client.get(f"/ops/tasks/secret/{kind}/")
        assert response.status_code == 200, (kind, response.status_code)


def test_a_key_change_page_is_not_on_the_list_and_key_pages_are():
    """A key change's page opens without a check; only the decision asks."""
    assert not _listed("/ops/status/keys/change/7/")
    assert _listed("/ops/status/keys/stripe/")
    assert _listed("/ops/status/keys/bank-connections/")


def test_make_production_and_preview_are_on_the_list():
    # They ask on opening (core.fresh_mfa.REGISTRY, SEC-002); the stage decides whether
    # the page is offered, so only the list is checked here.
    assert _listed("/ops/tasks/make-production/")
    assert _listed("/ops/tasks/preview/")


def test_mail_hold_open_is_on_the_list():
    # It asks only while the hold is on (comms/tests cover the view); the walk lands there.
    assert _listed("/board/mail-hold/open/")


def test_the_list_never_names_a_whole_section():
    """A pattern for all of /ops/tasks/ or /ops/status/ would again expect a check on
    routine pages; each pattern names a page or a page family."""
    for p in _expected():
        for whole in ("/ops/tasks/", "/ops/status/", "/ops/status/keys/", "/board/"):
            assert not p.fullmatch(whole) and not p.match(whole), (p.pattern, whole)
