"""A delayed removal of email keys is checked again when it takes effect
(0.48.0): at the Medium security level a removal waits 24 hours; if by then
its method is the one sending and the server's own settings would not send
that way, nothing is removed."""

from __future__ import annotations

import datetime

import pytest
from django.utils import timezone

from community.models import Role
from community.tests.factories import make_member
from core import credentials
from core.tests.test_email_method import _smtp, _smtp2go

pytestmark = pytest.mark.django_db


def test_a_delayed_removal_that_would_stop_email_is_not_done(settings):
    admin = make_member(roles=[Role.SYSADMIN])
    settings.EMAIL_PROVIDER = "smtp2go"  # the server's own choice
    settings.EMAIL_HOST = "localhost"  # no relay on the server
    settings.SMTP2GO_API_KEY = ""
    _smtp(admin)
    _smtp2go(admin)
    make_member(board=True)  # from now on email changes wait 24 hours (Medium)
    assert credentials.sending_method() == "smtp2go"
    removal = credentials.clear(admin, "smtp")  # allowed: SMTP is not in use
    assert removal.wait_hours == 24 and removal.approvals_needed == 0
    later = timezone.now() + datetime.timedelta(hours=25)
    cs = next(c for c in credentials._load(later).changes if c.change.pk == removal.pk)
    assert cs.state == credentials.ACTIVE  # nothing changed: it takes effect
    # During the notice period the server switches to SMTP: the removal would
    # now stop email, so it is not done.
    settings.EMAIL_PROVIDER = "smtp"
    state = credentials._load(later)
    cs = next(c for c in state.changes if c.change.pk == removal.pk)
    assert cs.state == credentials.STOPS_EMAIL and "would stop email" in cs.words
    assert state.values["EMAIL_HOST"].value == "smtp.example.org"  # kept
