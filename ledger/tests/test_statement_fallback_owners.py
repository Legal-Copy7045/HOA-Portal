"""The letter after a failed statement email goes to the owner whose email
failed, and to nobody who already has the statement."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.utils import timezone

from comms.models import AfterCommitSend, AfterCommitSendAttempt, Mailing
from community import services as community
from community.models import (
    Account,
    AccountContact,
    ContactKind,
    ContactProfile,
    Person,
)
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import statement_email

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def real_backend(settings):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""


@pytest.fixture
def lot():
    return LotFactory(street_address="7 Lakeview Lane\nAnytown, PA 19380")


def _owner(lot, name, email="", consent=False):
    with system_access("test"):
        p = Person.objects.create(display_name=name, email=email)
    community.record_ownership(person=p, lot=lot, start_date=days_ago(300), actor=SYSTEM)
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=p,
            defaults={
                "electronic_notice_consent": consent,
                "consent_changed_at": timezone.now() - datetime.timedelta(days=30),
            },
        )
    return p


def _run(lot, bad, capture, before_letter=None):
    """The month's statement with the mail service refusing these addresses:
    (who was emailed, who the letters are to)."""
    from django.core.mail.backends.locmem import EmailBackend

    real, day = EmailBackend.send_messages, timezone.localdate()

    def send(self, messages):
        if any(set(m.recipients()) & set(bad) for m in messages):
            raise OSError
        return real(self, messages)

    with system_access("test"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    mail.outbox.clear()
    with mock.patch.object(EmailBackend, "send_messages", send), capture(execute=False) as calls:
        statement_email.send_for_account(account, year=day.year, month=day.month)
    if before_letter:
        before_letter()
    with capture(execute=True):
        for call in calls:
            call()
    with system_access("test"):
        groups = [g for m in Mailing.objects.all() for g in m.groups]
    return {a for m in mail.outbox for a in m.to}, {p for g in groups for p in g["people"]}


def test_a_co_owner_whose_email_went_gets_no_letter(lot, django_capture_on_commit_callbacks):
    casey = _owner(lot, "Casey Madeup", "casey@example.com", True)
    _owner(lot, "Morgan Madeup", "morgan@example.com", True)
    sent, letters = _run(lot, ["casey@example.com"], django_capture_on_commit_callbacks)
    assert sent == {"morgan@example.com"} and letters == {casey.pk}


def test_a_co_owner_on_paper_gets_no_second_letter(lot, django_capture_on_commit_callbacks):
    casey = _owner(lot, "Casey Madeup", "casey@example.com", True)
    _owner(lot, "Morgan Madeup")
    _sent, letters = _run(lot, ["casey@example.com"], django_capture_on_commit_callbacks)
    assert letters == {casey.pk}


def test_a_household_members_failed_email_mails_no_owner(lot, django_capture_on_commit_callbacks):
    _owner(lot, "Casey Madeup", "casey@example.com", True)
    with system_access("test"):
        kit = Person.objects.create(display_name="Kit Helper", email="kit@example.com")
        ContactProfile.objects.create(person=kit, electronic_notice_consent=True)
        AccountContact.objects.create(
            account=Account.objects.get(lot=lot),
            person=kit,
            kind=ContactKind.VIEW_ONLY,
            start_date=days_ago(9),
        )
    sent, letters = _run(lot, ["kit@example.com"], django_capture_on_commit_callbacks)
    assert sent == {"casey@example.com"} and letters == set()
    # Settled: not tried again, and not reported as a failure.
    assert AfterCommitSend.objects.count() == 1
    assert AfterCommitSendAttempt.objects.get().done


def test_both_owners_get_one_when_both_fail(lot, django_capture_on_commit_callbacks):
    both = {
        _owner(lot, "Casey Madeup", "casey@example.com", True).pk,
        _owner(lot, "Morgan Madeup", "morgan@example.com", True).pk,
    }
    sent, letters = _run(
        lot, ["casey@example.com", "morgan@example.com"], django_capture_on_commit_callbacks
    )
    assert sent == set() and letters == both


def test_an_owner_who_signs_in_reads_it_online(lot, django_capture_on_commit_callbacks):
    casey = _owner(lot, "Casey Madeup", "casey@example.com", True)
    user = make_member(email="morgan@example.com", lots=[lot])
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=user.person, defaults={"electronic_notice_consent": True}
        )
    with mock.patch("payments.pay_codes.signed_up", lambda ids: {user.pk} & set(ids)):
        _sent, letters = _run(
            lot, ["casey@example.com", "morgan@example.com"], django_capture_on_commit_callbacks
        )
    assert letters == {casey.pk}


def test_an_owner_who_went_back_to_mail_meanwhile_gets_it(lot, django_capture_on_commit_callbacks):
    casey = _owner(lot, "Casey Madeup", "casey@example.com", True)

    def back_to_mail():
        with system_access("test"):
            ContactProfile.objects.filter(person=casey).update(
                electronic_notice_consent=False, consent_changed_at=timezone.now()
            )

    _sent, letters = _run(
        lot, ["casey@example.com"], django_capture_on_commit_callbacks, back_to_mail
    )
    assert letters == {casey.pk}


def test_the_owners_one_email_covered_get_the_letter_too(lot, django_capture_on_commit_callbacks):
    casey = _owner(lot, "Casey Madeup", "casey@example.com", True)
    morgan = _owner(lot, "Morgan Madeup")
    with mock.patch("comms.owner_comms.one_owner_rule", lambda: (True, "Decl.")):
        _sent, letters = _run(lot, ["casey@example.com"], django_capture_on_commit_callbacks)
    assert letters == {casey.pk, morgan.pk}


def test_a_home_sold_since_writes_to_the_seller_whose_email_failed(
    lot, django_capture_on_commit_callbacks
):
    casey = _owner(lot, "Casey Madeup", "casey@example.com", True)
    morgan = _owner(lot, "Morgan Madeup", "morgan@example.com", True)

    def sold():
        with system_access("test"):
            for p, street in ((casey, "5 Hillcrest Road"), (morgan, "6 Hillcrest Road")):
                ContactProfile.objects.filter(person=p).update(
                    mail_to_home=False,
                    mail_street=street,
                    mail_city="Farville",
                    mail_state="NJ",
                    mail_zip="08000",
                )
            buyer = Person.objects.create(display_name="Quinn Buyer")
        community.transfer_lot(
            lot, new_owners=[buyer], transfer_date=timezone.localdate(), actor=SYSTEM
        )

    _sent, letters = _run(lot, ["casey@example.com"], django_capture_on_commit_callbacks, sold)
    assert letters == {casey.pk}


def test_a_household_members_email_never_stands_for_the_owners(
    lot, django_capture_on_commit_callbacks
):
    casey = _owner(lot, "Casey Madeup", "casey@example.com", True)
    morgan = _owner(lot, "Morgan Madeup")
    with system_access("test"):
        kit = Person.objects.create(display_name="Kit Helper", email="kit@example.com")
        ContactProfile.objects.create(person=kit, electronic_notice_consent=True)
        AccountContact.objects.create(
            account=Account.objects.get(lot=lot),
            person=kit,
            kind=ContactKind.VIEW_ONLY,
            start_date=days_ago(9),
        )
    with mock.patch("comms.owner_comms.one_owner_rule", return_value=(True, "Bylaws 1")):
        sent, letters = _run(lot, ["casey@example.com"], django_capture_on_commit_callbacks)
    assert sent == {"kit@example.com"} and letters == {casey.pk, morgan.pk}


def test_an_address_taken_off_since_still_gets_the_letter(lot, django_capture_on_commit_callbacks):
    casey = _owner(lot, "Casey Madeup", "casey@example.com", True)

    def gone():
        with system_access("test"):
            person = Person.objects.get(pk=casey.pk)
            person.email = ""
            person.save()

    _sent, letters = _run(lot, ["casey@example.com"], django_capture_on_commit_callbacks, gone)
    assert letters == {casey.pk}


def test_an_owner_whose_email_bounces_is_on_paper_already(lot, django_capture_on_commit_callbacks):
    from comms import bounces
    from comms.models import EmailBounce
    from core import features

    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    casey = _owner(lot, "Casey Madeup", "casey@example.com", True)
    morgan = _owner(lot, "Morgan Madeup", "morgan@example.com", True)
    with system_access("test"):
        EmailBounce.objects.create(
            person=morgan,
            address_hash=bounces.address_hash("morgan@example.com"),
            kind="hard",
            mail_kind="statement",
            status="5.1.1",
            sent_at=timezone.now(),
            received_at=timezone.now(),
            dedupe="m",
        )
    _sent, letters = _run(lot, ["casey@example.com"], django_capture_on_commit_callbacks)
    assert letters == {casey.pk}
    assert [g["people"] for g in community.paper_statement_groups()] == [[morgan.pk]]


def test_an_owner_whose_login_is_off_is_on_paper_already(lot, django_capture_on_commit_callbacks):
    casey = _owner(lot, "Casey Madeup", "casey@example.com", True)
    off = make_member(email="off@example.com")
    community.record_ownership(person=off.person, lot=lot, start_date=days_ago(300), actor=SYSTEM)
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=off.person,
            defaults={
                "electronic_notice_consent": True,
                "consent_changed_at": timezone.now() - datetime.timedelta(days=30),
            },
        )
        type(off).objects.filter(pk=off.pk).update(is_active=False)
    _sent, letters = _run(lot, ["casey@example.com"], django_capture_on_commit_callbacks)
    assert letters == {casey.pk}
    assert [g["people"] for g in community.paper_statement_groups()] == [[off.person.pk]]
