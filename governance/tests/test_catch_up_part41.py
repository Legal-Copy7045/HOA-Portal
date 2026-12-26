"""Catch-up part 41 (#590): minutes mailed to a record merged since are not mailed again to
the person's surviving record. Fictional data only."""

import datetime
from types import SimpleNamespace
from unittest import mock

import pytest
from django.utils import timezone

from comms import papermail
from comms.models import Mailing
from community.models import Person
from core.scoping import system_access
from governance import live_minutes

pytestmark = pytest.mark.django_db


def test_a_merged_person_has_what_either_record_got():
    minutes = SimpleNamespace(pk=1, published_at=timezone.now() - datetime.timedelta(days=1))
    with system_access("t"):
        keeper, other = (Person.objects.create(display_name=n) for n in ("Casey", "Morgan"))
        twice = Person.objects.create(display_name="Casey M", merged_into=keeper)
    with (
        mock.patch.object(live_minutes, "_paper_subject", return_value="Minutes"),
        mock.patch.object(live_minutes, "_paper_letter", return_value="Text"),
        system_access("t"),
    ):
        subject, body = papermail.as_kept("Minutes", "Text")
        Mailing.objects.create(
            subject=subject,
            body=body,
            groups=[{"people": [twice.pk]}],
            letter_date=timezone.localdate(),
            homes_count=1,
            letters_count=1,
        )
        groups = [{"people": [keeper.pk]}, {"people": [other.pk]}]
        assert live_minutes._missed(minutes, groups) == groups[1:]
