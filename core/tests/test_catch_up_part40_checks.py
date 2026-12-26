"""Catch-up part 40, #592, #619 and #640: the restart warning, the test email and an
inspection plan's first day. Fictional data only."""
# ruff: noqa: F811 (other files' own fixtures are imported)

from __future__ import annotations

import datetime
import io

import pytest
from django.core import mail
from django.core.management import call_command
from django.db import DatabaseError
from django.urls import reverse
from django.utils import timezone

from core import busy
from core.models import PortalPresence
from core.tests.test_busy import _uses, admin, owner, recording  # noqa: F401

pytestmark = pytest.mark.django_db


def test_a_look_up_that_fails_says_so_and_is_never_in_the_way(client, admin, monkeypatch):
    def broken(*args, **kw):
        raise DatabaseError("away")

    monkeypatch.setattr(busy, "_current", broken)
    client.force_login(admin)
    page = client.get(reverse("server_reboot")).content.decode()
    assert "can't tell right now" in page and "You are not counted" not in page
    assert busy.current(None).unknown and not busy.current(None).active


def test_a_sign_out_during_the_note_leaves_nothing(owner, monkeypatch):
    """The session ends between the check before the row and the row itself."""
    client = _uses(owner)
    row = PortalPresence.objects.values("key", "user_id", "role", "device", "seen_at").get()
    session = client.session
    PortalPresence.objects.all().delete()
    answers = iter([True, False])
    monkeypatch.setattr(type(session), "exists", lambda self, key: next(answers, False))
    busy._write(row, session)
    assert not PortalPresence.objects.exists()


# --- Smaller ones --------------------------------------------------------------------------------


def test_the_test_email_to_the_admins_alone_is_no_failure(settings):
    settings.ADMINS = [("Fictional Admin", "admin@example.test")]
    out = io.StringIO()
    call_command("sendtestemail", "--admins", stdout=out)
    assert [m.to for m in mail.outbox if m.to] == [["admin@example.test"]]


def test_an_inspection_plan_never_starts_at_the_end_of_time(admin):
    from operations import inspections
    from operations.inspection_views import PlanForm

    today = timezone.localdate()
    for day, fine in (
        ("9999-12-30", False),
        (str(today + datetime.timedelta(days=inspections.LATEST_START)), True),
        ("", True),
    ):
        form = PlanForm({"starts_on": day}, user=admin)
        assert ("starts_on" not in form.errors) is fine
