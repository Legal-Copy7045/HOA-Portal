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


SECOND = "2,102 Fictional Lane,Pat Imaginary,pat.i@example.com,2019-06-14,{},{}"


def _with_home(client, board, phone="215-555-0100"):
    """Pat owns lot 1 on record without a phone; the file gives lot 2 as well."""
    pat = _owner(
        LotFactory(number=1, street_address="100 Fictional Lane"),
        "Pat Imaginary",
        "pat.i@example.com",
    )
    record = _upload(client, _csv(PAT.format(phone, ",,,"), SECOND.format(phone, ",,,")))
    return pat, record


def test_a_phone_asked_about_on_one_home_is_the_boards_choice_alone(client, board):
    pat, record = _with_home(client, board)
    _page, result = _plan(client, record)
    assert [c.field for c in result.conflicts] == ["phone"] and result.contacts == []
    _import(client, record, choices={f"choice-1-phone-{pat.pk}": "file"})
    record.refresh_from_db()
    assert record.imported_at and len(_phones(pat)) == 1


def test_the_same_phone_chosen_on_two_homes_is_added_once(client, board):
    pat, record = _with_home(client, board)
    from community import services
    from community.tests.factories import days_ago
    from core.policy import SYSTEM

    services.record_ownership(
        person=pat,
        lot=LotFactory(number=2, street_address="102 Fictional Lane"),
        start_date=days_ago(300),
        actor=SYSTEM,
    )
    chosen = {f"choice-{n}-phone-{pat.pk}": "file" for n in (1, 2)}
    _import(client, record, choices=chosen)
    record.refresh_from_db()
    assert record.imported_at and len(_phones(pat)) == 1


def test_two_homes_with_the_same_details_count_one_person(client, board):
    pat = _person()
    rows = (PAT.format("215-555-0100", POST), SECOND.format("215-555-0100", POST))
    record = _upload(client, _csv(*rows))
    _page, result = _plan(client, record)
    assert len(result.contacts) == 1 and result.counts()["contacts"] == 1
    _import(client, record)
    assert len(_phones(pat)) == 1


def test_a_different_phone_on_each_home_keeps_both(client, board):
    pat = _person()
    rows = (PAT.format("215-555-0100", ",,,"), SECOND.format("215-555-0111", ",,,"))
    record = _upload(client, _csv(*rows))
    assert _plan(client, record)[1].counts()["contacts"] == 1
    _import(client, record)
    assert len(_phones(pat)) == 2


def test_details_reach_the_right_one_of_two_people_with_one_email(client, board):
    casey, morgan = (_person(n, "home@example.com") for n in ("Casey Madeup", "Morgan Madeup"))
    row = PAT.replace("Pat Imaginary,pat.i@", "Morgan Madeup,home@")
    record = _upload(client, _csv(row.format("215-555-0100", POST)))
    _import(client, record)
    assert len(_phones(morgan)) == 1 and _profile(morgan).mail_street == "PO Box 9"
    assert _phones(casey) == []


def test_someone_without_a_login_is_told_by_email(
    client, board, mailoutbox, django_capture_on_commit_callbacks
):
    _person()
    record = _upload(client, _csv(PAT.format("215-555-0100", POST)))
    with django_capture_on_commit_callbacks(execute=True):
        _import(client, record)
    told = [m for m in mailoutbox if "pat.i@example.com" in m.to]
    assert len(told) == 2 and all("555" not in m.body and "Box" not in m.body for m in told)


def test_a_full_phone_list_never_stops_the_other_homes(client, board):
    pat = _person()
    with system_access("t"):
        for n in range(10):
            ContactMethod.objects.create(person=pat, kind="email", value=f"p{n}@example.com")
    record = _upload(client, _csv(PAT.format("215-555-0100", POST)))
    _import(client, record)
    record.refresh_from_db()
    assert record.imported_at and _phones(pat) == []
    assert _profile(pat).mail_street == "PO Box 9"
    assert record.counts["conflict_list"] == [[1, "Phone", ri.NOT_ADDED, "kept"]]
    done = client.get(reverse("register_import_detail", args=[record.pk])).content.decode()
    assert "could not be added" in done


def test_a_repeated_row_with_another_phone_is_said(client, board):
    rows = (PAT.format("215-555-0100", POST), PAT.format("215-555-0111", ",,,"))
    _page, result = _plan(client, _upload(client, _csv(*rows)))
    (note,) = [n.message for n in result.notes]
    assert "row 3 repeats row 2" in note and "a different phone, which was not used" in note


def test_another_phone_on_a_second_home_is_said_while_the_first_is_asked(client, board):
    _owner(
        LotFactory(number=1, street_address="100 Fictional Lane"),
        "Pat Imaginary",
        "pat.i@example.com",
    )
    rows = (PAT.format("215-555-0100", ",,,"), SECOND.format("215-555-0111", ",,,"))
    _page, result = _plan(client, _upload(client, _csv(*rows)))
    assert result.contacts == []
    assert [(n.lot, n.message) for n in result.notes] == [(2, ri.ASKED_OTHER.format(what="phone"))]


def test_a_refused_change_is_audited_and_the_import_goes_on(client, board):
    from audit.models import AuditEvent

    member = make_member(email="pat.i@example.com")
    with system_access("t"):
        Person.objects.filter(pk=member.person.pk).update(
            display_name="Pat Imaginary", email="pat.i@example.com"
        )
    record = _upload(client, _csv(PAT.format("215-555-0100", POST)))
    with mock.patch("accounts.mfa_reset.approved_reset_pending", return_value=True):
        _import(client, record)
    record.refresh_from_db()
    assert record.imported_at and _phones(member.person) == []
    assert record.counts["contacts"] == 0  # nobody got anything
    assert AuditEvent.objects.filter(action="contact.staff_change_refused").count() == 2


def test_a_phone_already_on_record_is_not_noted_again(client, board):
    pat = _owner(
        LotFactory(number=1, street_address="100 Fictional Lane"),
        "Pat Imaginary",
        "pat.i@example.com",
    )
    with system_access("t"):
        ContactMethod.objects.create(person=pat, kind="phone", value="+12155550111")
    rows = (PAT.format("215-555-0100", ",,,"), SECOND.format("215-555-0111", ",,,"))
    _page, result = _plan(client, _upload(client, _csv(*rows)))
    assert [c.field for c in result.conflicts] == ["phone"]
    assert result.contacts == [] and result.notes == []


@pytest.mark.parametrize("choice", ["file", "portal"])
def test_an_owner_with_another_email_on_record_is_one_person_on_both_homes(client, board, choice):
    from community.models import Ownership

    pat = _owner(
        LotFactory(number=1, street_address="100 Fictional Lane"),
        "Pat Imaginary",
        "old@example.com",
    )
    record = _upload(client, _csv(PAT.format("", ",,,"), SECOND.format("", ",,,")))
    _import(client, record, choices={f"choice-1-email-{pat.pk}": choice})
    record.refresh_from_db()
    assert record.imported_at
    with system_access("t"):
        assert Ownership.objects.active().get(lot__number=2).person_id == pat.pk
        email = Person.objects.get(pk=pat.pk).email
    assert email == ("pat.i@example.com" if choice == "file" else "old@example.com")


@pytest.mark.parametrize("where", ["profile", "list"])
def test_an_address_typed_before_the_one_for_post_is_kept_and_said(client, board, where):
    """Letters still go to it (services.postal_address)."""
    from community.services import postal_address

    pat, old = _person(), "PO Box 77\nExampleton, PA 19000"
    with system_access("t"):
        if where == "profile":
            ContactProfile.objects.create(person=pat, mailing_address=old)
        else:
            ContactMethod.objects.create(person=pat, kind="address", value=old)
    record = _upload(client, _csv(PAT.format("", POST)))
    _page, result = _plan(client, record)
    assert result.contacts == [] and ri.OTHER_MAILING in [n.message for n in result.notes]
    _import(client, record)
    assert postal_address(pat) == (old, "old")


def test_an_address_saved_while_the_import_runs_is_kept(client, board):
    """Saved after the last check: the file's is left out and the page says so."""
    pat, real = _person(), ri._fill_mailing

    def saved_first(person, m, **who):
        ContactProfile.objects.create(person=person, mail_to_home=True)
        real(person, m, **who)

    record = _upload(client, _csv(PAT.format("", POST)))
    with mock.patch.object(ri, "_fill_mailing", saved_first):
        _import(client, record)
    record.refresh_from_db()
    assert record.imported_at and record.counts["contacts"] == 0
    assert [1, ri.FIELD_LABELS["mailing"], ri.NOT_ADDED, "kept"] in record.counts["conflict_list"]
    assert not _profile(pat) or not _profile(pat).mail_street


def _named(user, name, lot):
    from community.models import Ownership

    with system_access("t"):
        Person.objects.filter(pk=user.person.pk).update(display_name=name)
        Ownership.objects.create(
            person=user.person, lot=lot, start_date="2020-01-01", ownership_type="sole"
        )


BOTH = ("1,100 Fictional Lane,{0},2019-06-14,,,,,", "2,102 Fictional Lane,{0},2019-06-14,,,,,")


def test_the_importers_second_home_under_another_email_is_left_for_another_member(client, board):
    """It never stops the import of everybody else's homes."""
    make_member(board=True)
    _named(board, "Morgan Lakeview", LotFactory(number=1, street_address="100 Fictional Lane"))
    me = "Morgan Lakeview,m.old@example.com"
    other = "3,104 Fictional Lane,Casey Madeup,casey@example.com,2019-06-14,,,,,"
    record = _upload(client, _csv(*(row.format(me) for row in BOTH), other))
    _page, result = _plan(client, record)
    assert result.own_lots == [2] and list(result.fill) == [3]
    _import(client, record)
    record.refresh_from_db()
    assert record.imported_at


def test_the_only_board_members_second_home_lists_them_first(client, board):
    """Their co-owner's row comes first in the file, and theirs has another email."""
    from community.models import Ownership

    _named(board, "Morgan Lakeview", LotFactory(number=1, street_address="100 Fictional Lane"))
    me = "Morgan Lakeview,m.old@example.com"
    casey = BOTH[1].format("Casey Lakeview,casey@example.com")
    record = _upload(client, _csv(BOTH[0].format(me), casey, BOTH[1].format(me)))
    _import(client, record)
    record.refresh_from_db()
    assert record.imported_at
    with system_access("t"):
        people = set(
            Ownership.objects.active().filter(lot__number=2).values_list("person_id", flat=True)
        )
    assert len(people) == 2 and board.person.pk in people


def test_an_address_nobody_has_yet_stays_with_the_new_owner(client, board):
    pat = _owner(
        LotFactory(number=1, street_address="100 Fictional Lane"), "Pat Imaginary", "o@example.com"
    )
    rows = (
        BOTH[0].format("Pat Imaginary,family@example.com"),
        BOTH[1].format("Casey Madeup,family@example.com"),
    )
    record = _upload(client, _csv(*rows))
    _import(client, record)
    with system_access("t"):
        assert Person.objects.get(email="family@example.com").display_name == "Casey Madeup"
        assert Person.objects.get(pk=pat.pk).email == "o@example.com"


@pytest.mark.parametrize("left", ["household", "other owners"])
def test_an_owner_whose_email_waits_is_one_person_on_both_homes(client, board, left):
    """No email on record, and the file's isn't filled in on their first home: they
    share it with the importer, or the file lists other owners there."""
    from community.models import Ownership

    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    pat = _owner(lot, "Pat Imaginary", "")
    rows = [row.format("Pat Imaginary,pat.i@example.com") for row in BOTH]
    if left == "household":
        make_member(board=True)
        _named(board, "Morgan Lakeview", lot)
    rows.append(BOTH[0].format("Morgan Lakeview," if left == "household" else "Casey Madeup,"))
    record = _upload(client, _csv(*rows))
    _import(client, record)
    record.refresh_from_db()
    assert record.imported_at
    with system_access("t"):
        assert Ownership.objects.active().get(lot__number=2).person_id == pat.pk
        assert Person.objects.filter(display_name="Pat Imaginary").count() == 1


def test_a_son_with_almost_the_same_name_is_never_his_father(client, board):
    from community.models import Ownership

    father = _owner(LotFactory(number=1, street_address="100 Fictional Lane"), "John A. Madeup", "")
    record = _upload(
        client,
        _csv(
            BOTH[0].format("John A. Madeup,john.a@example.com"),
            *[row.format("John Madeup,john.s@example.com") for row in BOTH],
        ),
    )
    _import(client, record)
    record.refresh_from_db()
    assert record.imported_at
    with system_access("t"):
        son = Ownership.objects.active().get(lot__number=2).person
    assert son.pk != father.pk and son.display_name == "John Madeup"
