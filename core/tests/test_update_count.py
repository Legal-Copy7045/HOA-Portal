"""A "(1)" on System status when a newer release is ready to install (owner
2026-12-12: "add a (1) to the system status or server tasks when there's a
new version to install"). One My items entry for whoever may install it,
counted on the System status menu entry; none while an install is asked
for, running or scheduled, for an older release (D206), or for people who
cannot open System status."""

from __future__ import annotations

import datetime

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.models import UpdateStatus
from core.my_items import items_for, nav_counts

pytestmark = pytest.mark.django_db

NEWER = "99.0.0"


def _status(**kw):
    now = timezone.now()
    values = {
        "behind": 3,
        "latest_version": NEWER,
        "agent_seen_at": now,
        "checked_at": now - datetime.timedelta(minutes=3),
        "state": "idle",
        **kw,
    }
    return UpdateStatus.objects.update_or_create(pk=1, defaults=values)[0]


def _release_items(user):
    return [i for i in items_for(user) if "ready to install" in i.title]


def test_a_newer_release_counts_one_on_system_status(client):
    admin = make_member(roles=[Role.SYSADMIN])
    _status()
    (item,) = _release_items(admin)
    assert item.title == f"Version {NEWER} is ready to install"
    # D-SYSADMIN: it opens Updates and restarts and counts on the menu's
    # System administration entry.
    assert item.url == reverse("sysadmin_area", args=["updates"])
    assert nav_counts(admin)["sysadmin_home"] == 1
    client.force_login(admin)
    page = client.get(reverse("sysadmin_home")).content.decode()
    link = page[page.index(f'href="{reverse("sysadmin_home")}"') :]
    link = link[: link.index("</a>")]
    assert '<span class="badge-count">1<span class="sr-only"> waiting on you' in link
    # A sysadmin's waiting items are on their dashboard (My items is the board's page).
    html = client.get(reverse("home")).content.decode()
    assert f"Version {NEWER} is ready to install" in html


@pytest.mark.parametrize("state", ["requested", "running", "scheduled"])
def test_no_count_while_an_install_is_on_its_way(state):
    admin = make_member(roles=[Role.SYSADMIN])
    _status(state=state)
    assert not _release_items(admin)
    assert "system_status" not in nav_counts(admin)


def test_no_count_when_up_to_date_or_offered_an_older_release():
    admin = make_member(roles=[Role.SYSADMIN])
    _status(behind=0, latest_version=settings.APP_RELEASE)
    assert not _release_items(admin)
    _status(behind=2, latest_version="0.1.0")
    assert not _release_items(admin)
    _status(behind=2, latest_version=settings.APP_RELEASE)  # same release, newer commits
    assert not _release_items(admin)


def test_only_people_who_may_install_see_it():
    _status()
    owner = make_member(lots=[LotFactory()])
    assert not _release_items(owner)
    assert "system_status" not in nav_counts(owner)
