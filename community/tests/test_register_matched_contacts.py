"""The register import keeps the phone and mailing address of owners already
in the portal (D-GOLIVE-FIXES, go-live rehearsal 2026-12-25): added when they
have none on record, never replacing anything, and said when left out. All
data here is fictional."""

from __future__ import annotations

from unittest import mock

import pytest
from django.urls import reverse

from community import register_import as ri
from community.models import ContactMethod, ContactProfile, Person
from community.tests.factories import LotFactory, make_member
from community.tests.test_register_emails import _fresh, _import, _owner, _upload
from core.scoping import system_access
from documents.models import ScanResult

pytestmark = pytest.mark.django_db

HEADER = (
    "lot,street_address,owner_name,owner_email,owner_since,owner_phone,"
    "mailing_street,mailing_city,mailing_state,mailing_zip"
)
PAT = "1,100 Fictional Lane,Pat Imaginary,pat.i@example.com,2019-06-14,{},{}"
POST = "PO Box 9,Exampleton,PA,19000"


@pytest.fixture(autouse=True)
def clean_scan(monkeypatch):
    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.CLEAN, "test"))


@pytest.fixture
def board(client):
    user = make_member(board=True)
    _fresh(client, user)
    return user


def _csv(*rows):
    from django.core.files.uploadedfile import SimpleUploadedFile

    text = HEADER + "\n" + "\n".join(rows) + "\n"
    return SimpleUploadedFile("register.csv", text.encode(), content_type="text/csv")


def _person(name="Pat Imaginary", email="pat.i@example.com"):
    with system_access("t"):
        return Person.objects.create(display_name=name, email=email)


def _phones(person):
    with system_access("t"):
        return list(
            ContactMethod.objects.filter(person=person, kind="phone").values_list(
                "value", flat=True
            )
        )


def _profile(person):
    with system_access("t"):
        return ContactProfile.objects.filter(person=person).first()


def _plan(client, record):
    page = client.get(reverse("register_import_detail", args=[record.pk]))
    return page, page.context["result"]


def test_someone_already_in_the_portal_gets_the_files_details(client, board):
    pat = _person()
    record = _upload(client, _csv(PAT.format("215-555-0100", POST)))
    page, result = _plan(client, record)
    assert [c["person_id"] for c in result.contacts] == [pat.pk]
    assert b'data-testid="contacts-count">1<' in page.content
    _import(client, record)
    assert len(_phones(pat)) == 1
    profile = _profile(pat)
    assert profile.mail_to_home is False and profile.mail_street == "PO Box 9"
    record.refresh_from_db()
    assert record.counts["contacts"] == 1


def test_it_asks_for_a_check_first(client, board):
    pat = _person()
    record = _upload(client, _csv(PAT.format("215-555-0100", POST)))
    expect = _plan(client, record)[1].fingerprint()
    session = client.session
    del session["account_authentication_methods"]  # no fresh passkey or app check
    session.save()
    response = client.post(reverse("register_import_run", args=[record.pk]), {"expect": expect})
    assert response.status_code == 302
    record.refresh_from_db()
    assert record.imported_at is None and _phones(pat) == []


def test_a_choice_on_record_is_kept_and_said(client, board):
    pat = _person()
    with system_access("t"):
        ContactProfile.objects.create(person=pat, mail_to_home=True)
    record = _upload(client, _csv(PAT.format("", POST)))
    _page, result = _plan(client, record)
    assert result.contacts == [] and ri.OTHER_MAILING in [n.message for n in result.notes]
    _import(client, record)
    assert _profile(pat).mail_to_home is True and not _profile(pat).mail_street


def test_details_never_go_to_someone_with_another_name(client, board):
    other = _person(name="Casey Madeup")
    record = _upload(client, _csv(PAT.format("215-555-0100", POST)))
    assert _plan(client, record)[1].contacts == []
    _import(client, record)
    assert _phones(other) == [] and _profile(other) is None


def test_an_owner_of_two_homes_keeps_what_the_second_row_gives(client, board):
    record = _upload(
        client,
        _csv(
            PAT.format("", ",,,"),
            "2,102 Fictional Lane,Pat Imaginary,pat.i@example.com,2019-06-14,215-555-0100," + POST,
        ),
    )
    _import(client, record)
    with system_access("t"):
        pat = Person.objects.get(email="pat.i@example.com")
    assert len(_phones(pat)) == 1 and _profile(pat).mail_street == "PO Box 9"


def test_a_middle_name_is_still_the_same_person(client, board):
    """The import matches on the email and the first and last name; the details follow."""
    pat = _person()
    row = PAT.replace("Pat Imaginary", "Pat Q. Imaginary")
    record = _upload(client, _csv(row.format("215-555-0100", POST)))
    assert len(_plan(client, record)[1].contacts) == 1
    _import(client, record)
    assert len(_phones(pat)) == 1 and _profile(pat).mail_street == "PO Box 9"


def test_a_second_homes_other_mailing_address_is_said(client, board):
    record = _upload(
        client,
        _csv(
            PAT.format("", POST),
            "2,102 Fictional Lane,Pat Imaginary,pat.i@example.com,2019-06-14,,"
            "7 Sample Road,Exampleton,PA,19000",
        ),
    )
    _page, result = _plan(client, record)
    assert [(n.lot, n.message) for n in result.notes] == [(2, ri.SECOND_MAILING)]
    _import(client, record)
    with system_access("t"):
        pat = Person.objects.get(email="pat.i@example.com")
    assert _profile(pat).mail_street == "PO Box 9"


def test_another_phone_on_record_is_kept_and_said(client, board):
    pat = _person()
    with system_access("t"):
        ContactMethod.objects.create(person=pat, kind="phone", value="+16105550111")
    record = _upload(client, _csv(PAT.format("215-555-0100", ",,,")))
    _page, result = _plan(client, record)
    assert result.contacts == [] and [n.message for n in result.notes] == [ri.OTHER_PHONE]
    _import(client, record)
    assert _phones(pat) == ["+16105550111"]


def test_someone_who_signs_in_is_told(client, board):
    member = make_member(email="pat.i@example.com")
    with system_access("t"):
        Person.objects.filter(pk=member.person.pk).update(
            display_name="Pat Imaginary", email="pat.i@example.com"
        )
    second = "2,102 Fictional Lane,Pat Imaginary,pat.i@example.com,2019-06-14,215-555-0100,"
    record = _upload(client, _csv(PAT.format("215-555-0100", POST), second + POST))
    with mock.patch("community.services._staff_change_notice") as told:
        _import(client, record)
    assert told.call_args_list and told.call_args_list[0][0][0].pk == member.person.pk
    assert len(_phones(member.person)) == 1
    assert _profile(member.person).mail_street == "PO Box 9"


def test_a_shared_email_never_carries_the_other_owners_details(client, board):
    record = _upload(
        client,
        _csv(
            PAT.format("", ",,,"),
            "2,102 Fictional Lane,Casey Madeup,pat.i@example.com,2019-06-14,215-555-0100," + POST,
        ),
    )
    _import(client, record)
    with system_access("t"):
        pat = Person.objects.get(display_name="Pat Imaginary")
    assert _phones(pat) == [] and _profile(pat) is None


def test_details_come_too_when_the_file_fills_in_the_email(client, board):
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot, "Pat Imaginary")
    record = _upload(
        client,
        _csv(
            PAT.format("", ",,,"),
            "2,102 Fictional Lane,Pat Imaginary,pat.i@example.com,2019-06-14,215-555-0100," + POST,
        ),
    )
    _import(client, record)
    assert len(_phones(pat)) == 1 and _profile(pat).mail_street == "PO Box 9"
