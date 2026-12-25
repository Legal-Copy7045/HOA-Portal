"""The courtesy payment reminder also goes to an owner without a login who
chose email (D-NOLOGIN: a login is the owner's choice, email must not need
one). They get no signed-in link; an owner who never chose email, or has no
email on record, is still left to the mailed notices."""

import datetime

import pytest
from django.core import mail
from django.utils import timezone

from community import services as community
from community.models import ContactProfile
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import accounting as acc
from ledger import collection_policy as cp
from ledger import services
from ledger.models import EntryKind

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


@pytest.fixture
def w():
    board = make_member(board=True)
    lot = LotFactory()
    person = community.record_person(
        display_name="Pat Example", email="pat@example.test", actor=board
    )
    community.record_ownership(person=person, lot=lot, start_date=days_ago(200), actor=SYSTEM)
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=4500,
        description="Dues",
        posted_on=TODAY - datetime.timedelta(days=40),
        actor=SYSTEM,
    )
    community.set_rule(
        key="collections.courtesy_reminder_day", value="1", citation="Board", actor=board
    )
    return {"board": board, "lot": lot, "person": person}


def _chose_email(person, yes=True):
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=person, defaults={"electronic_notice_consent": yes}
        )


def test_an_owner_without_a_login_who_chose_email_gets_the_reminder(
    w, django_capture_on_commit_callbacks
):
    _chose_email(w["person"])
    assert cp.reminder_emails(w["lot"]) == ["pat@example.test"]
    with django_capture_on_commit_callbacks(execute=True):
        assert acc.send_courtesy_reminders(today=TODAY) == 1
    (email,) = mail.outbox
    assert email.to == ["pat@example.test"]
    assert "$45.00 past due" in email.body
    # Nothing that needs a login; how to activate an account instead.
    assert "/my-account" not in email.body and "See your account" not in email.body
    assert "Activating it is your choice" in email.body
    with django_capture_on_commit_callbacks(execute=True):
        assert acc.send_courtesy_reminders(today=TODAY) == 0  # once a month


def test_an_owner_without_a_login_who_did_not_choose_email_gets_none(
    w, django_capture_on_commit_callbacks
):
    assert cp.reminder_emails(w["lot"]) == []
    _chose_email(w["person"], yes=False)
    with django_capture_on_commit_callbacks(execute=True):
        assert acc.send_courtesy_reminders(today=TODAY) == 0
    assert not mail.outbox


def test_an_owner_with_a_login_still_gets_the_signed_in_link(django_capture_on_commit_callbacks):
    board = make_member(board=True)
    lot = LotFactory()
    owner = make_member(lots=[lot])
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=4500,
        description="Dues",
        posted_on=TODAY - datetime.timedelta(days=40),
        actor=SYSTEM,
    )
    community.set_rule(
        key="collections.courtesy_reminder_day", value="1", citation="Board", actor=board
    )
    with django_capture_on_commit_callbacks(execute=True):
        assert acc.send_courtesy_reminders(today=TODAY) == 1
    (email,) = mail.outbox
    assert email.to == [owner.email] and "See your account:" in email.body
