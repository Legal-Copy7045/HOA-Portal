"""Leftover fixes for homes, bookings and set-up, each named by the issue it closes.
Fictional data only."""

from types import SimpleNamespace

import pytest
from django.core import mail

from community import config_transfer, merges, reservations, services, welcome_letter
from community.models import ContactProfile
from community.tests.test_reservations import (
    _at,
    _book,
    world,  # noqa: F401 (fixture)
)
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def test_a_booking_past_midnight_names_the_day_it_ends(
    world,  # noqa: F811
    django_capture_on_commit_callbacks,
):
    with django_capture_on_commit_callbacks(execute=True):
        res = _book(world, start=(3, 20), end=(4, 1))
        reservations.approve(res, actor=world["board"])
    body = next(m.body for m in mail.outbox if m.to == [world["owner_a"].email])
    ends = _at(4, 1)
    assert f"to {ends:%a %b %-d, %Y}, 1:00 AM" in body


def test_a_booked_area_cannot_be_put_away_from_its_form_either(world):  # noqa: F811
    _book(world)
    area = world["area"]
    with pytest.raises(services.CommunityError, match="upcoming booking"):
        services.save_common_area(
            area=area,
            name=area.name,
            kind=area.kind,
            active=False,
            actor=world["board"],
        )
    area.refresh_from_db()
    assert area.active


def test_a_merge_keeps_mail_to_my_home():
    """#395: the other record's address took the place of a choice somebody made."""
    from community.tests.factories import PersonFactory

    dup, keeper = PersonFactory(), PersonFactory()
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=dup,
            defaults={
                "mail_street": "PO Box 9",
                "mail_city": "Hillcrest",
                "mail_state": "PA",
                "mail_zip": "19000",
            },
        )
        ContactProfile.objects.update_or_create(person=keeper, defaults={"mail_to_home": True})
        dup.refresh_from_db()
        keeper.refresh_from_db()
        merges._copy_contacts(dup, keeper)
        profile = ContactProfile.objects.get(person=keeper)
    assert profile.mail_to_home and not profile.mail_street


def test_every_kind_of_welcome_letter_moves_to_the_new_portal(world):  # noqa: F811
    """#716: only the new owners' one did; the first owners' letter was lost."""
    for kind in welcome_letter.KINDS:
        welcome_letter.save(
            subject=f"Hello {kind}", body=f"Words for {kind}.", kind=kind, actor=world["board"]
        )
    entries = config_transfer._welcome_letter()
    assert [e["kind"] for e in entries] == list(welcome_letter.KINDS)
    assert {e["body"] for e in entries} == {f"Words for {k}." for k in welcome_letter.KINDS}


def test_an_older_files_one_welcome_letter_is_the_new_owners():
    old = {"subject": "Welcome", "body": "Welcome home."}
    (entry,) = config_transfer._welcome_entries(old)
    assert entry == {"kind": welcome_letter.OWNER, **old}


@pytest.mark.parametrize(("method", "words"), [("BANK", "bank account"), ("CARD", "card")])
def test_the_setup_page_names_the_kind_of_automatic_payment(world, monkeypatch, method, words):  # noqa: F811
    """#395: every household on a bank account read "card"."""
    from community import owner_setup
    from payments import autopay
    from payments.models import AutopayType

    saved = SimpleNamespace(method_type=AutopayType[method], person_id=None)
    monkeypatch.setattr(autopay, "for_payer", lambda user, lot: {"status": autopay.ON})
    monkeypatch.setattr(autopay, "state", lambda account: SimpleNamespace(method=saved))
    got = owner_setup.household_autopay(world["owner_a"], world["lot_a"])
    assert got["kind"] == words
