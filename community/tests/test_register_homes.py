"""Register rows the owner needs (owner 2026-12-07): joint owners with small
differences (a shared email, "Lane" and "Ln", the same row twice), and homes
with no owner yet, their address blank while still being built. All data
here is fictional."""

from __future__ import annotations

import csv
import datetime
import io
import time

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from community import register_import as ri
from community.models import Lot, Ownership, Person, RegisterImport
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from documents.models import ScanResult

pytestmark = pytest.mark.django_db

HEADER = "lot,street_address,owner_name,owner_email,owner_since,ownership_type"


@pytest.fixture(autouse=True)
def clean_scan(monkeypatch):
    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.CLEAN, "test"))


@pytest.fixture
def board(client):
    user = make_member(board=True)
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()
    return user


def _upload(client, *rows: str, header: str = HEADER) -> RegisterImport:
    text = header + "\n" + "\n".join(rows) + "\n"
    client.post(
        reverse("register_import"),
        {"file": SimpleUploadedFile("register.csv", text.encode(), content_type="text/csv")},
    )
    return RegisterImport.objects.latest("id")


def _check(client, record):
    return client.get(reverse("register_import_detail", args=[record.pk]))


def _import(client, record):
    expect = _check(client, record).context["fingerprint"]
    return client.post(
        reverse("register_import_run", args=[record.pk]), {"expect": expect}, follow=True
    )


def _problems(page) -> list[str]:
    return [str(p) for p in page.context["result"].problems]


def _notes(page) -> list[str]:
    return [str(n) for n in page.context["result"].notes]


# --- Joint owners: forgiving duplicates ----------------------------------------------------


def test_a_couple_sharing_one_email_is_accepted(client, board):
    record = _upload(
        client,
        "1,100 Fictional Lane,Pat Example,family@example.com,2019-06-14,joint",
        "1,100 Fictional Lane,Sam Example,family@example.com,2019-06-14,joint",
    )
    page = _check(client, record)
    assert _problems(page) == []
    assert (
        "lot 1: Pat Example and Sam Example share one email; it was given to Pat Example. "
        "Sam Example can add their own later"
    ) in _notes(page)
    _import(client, record)
    with system_access("t"):
        people = dict(Person.objects.values_list("display_name", "email"))
        assert Ownership.objects.active().filter(lot__number=1).count() == 2
    assert people["Pat Example"] == "family@example.com"
    assert people["Sam Example"] == ""


def test_a_shared_email_across_two_homes_is_the_same_person_as_today(client, board):
    """Across homes the email still identifies one person (the importer
    matches by email), so two different names on it is not a shared couple."""
    record = _upload(
        client,
        "1,100 Fictional Lane,Pat Example,pat@example.com,2019-06-14,",
        "2,102 Fictional Lane,Pat Example,pat@example.com,2020-06-14,",
    )
    page = _check(client, record)
    assert _problems(page) == []
    assert page.context["counts"]["people_created"] == 1


@pytest.mark.parametrize(
    "second",
    ["100 Fictional Ln", "100 fictional lane.", "100  Fictional   LANE", "100 Fictional Ln."],
)
def test_small_address_differences_on_one_home_are_the_same_address(client, board, second):
    record = _upload(
        client,
        "1,100 Fictional Lane,Pat Example,,2019-06-14,joint",
        f"1,{second},Sam Example,,2019-06-14,joint",
    )
    page = _check(client, record)
    assert _problems(page) == []
    _import(client, record)
    with system_access("t"):
        assert Lot.objects.get(number=1).street_address == "100 Fictional Lane"  # the first


def test_truly_different_addresses_on_one_home_are_a_problem_naming_both(client, board):
    record = _upload(
        client,
        "1,100 Fictional Lane,Pat Example,,2019-06-14,joint",
        "1,102 Fictional Lane,Sam Example,,2019-06-14,joint",
    )
    problems = _problems(_check(client, record))
    assert problems == [
        "row 3: lot 1 has two different addresses: 100 Fictional Lane and 102 Fictional Lane"
    ]


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("12 Oak Street", "12 oak st", True),
        ("12 Oak Road", "12 Oak Rd.", True),
        ("12 Oak Drive", "12 Oak Dr", True),
        ("12 Oak Court", "12 Oak Ct", True),
        ("12 Oak Circle", "12 Oak Cir", True),
        ("12 Oak Avenue", "12 Oak Ave", True),
        ("12 Oak Place", "12 Oak Pl", True),
        ("12 Oak Boulevard", "12 Oak Blvd", True),
        ("12 Oak Terrace", "12 Oak Ter", True),
        ("12 Oak Trail", "12 Oak Trl", True),
        ("12 Oak Way", "12 oak way", True),
        ("12 Oak Way", "14 Oak Way", False),
        ("12 Oak Lane", "12 Elm Lane", False),
    ],
)
def test_the_address_key(a, b, same):
    assert (ri.address_key(a) == ri.address_key(b)) is same


def test_the_same_owner_twice_is_skipped_with_a_note(client, board):
    record = _upload(
        client,
        "1,100 Fictional Lane,Pat Example,pat@example.com,2019-06-14,",
        "1,100 Fictional Lane,Pat Example,pat@example.com,2019-06-14,",
    )
    page = _check(client, record)
    assert _problems(page) == []
    assert "lot 1: row 3 repeats row 2; it was skipped" in _notes(page)
    _import(client, record)
    with system_access("t"):
        assert Ownership.objects.active().filter(lot__number=1).count() == 1


def test_a_shared_email_note_never_reaches_the_audit(client, board):
    from audit.models import AuditEvent

    record = _upload(
        client,
        "1,100 Fictional Lane,Pat Example,family@example.com,2019-06-14,joint",
        "1,100 Fictional Lane,Sam Example,family@example.com,2019-06-14,joint",
    )
    _import(client, record)
    with system_access("t"):
        for event in AuditEvent.objects.filter(action__startswith="register."):
            assert "Example" not in str(event.metadata) and "@" not in str(event.metadata)


# --- Homes with no owner yet ------------------------------------------------------------


def test_address_only_rows_make_homes_without_owners(client, board):
    record = _upload(client, "41,141 Fictional Lane,,,,", "42,143 Fictional Lane,,,,")
    page = _check(client, record)
    assert _problems(page) == []
    assert page.context["counts"]["homes_without_owners"] == 2
    assert b"2 homes without owners yet" in page.content
    assert b"New home, no owner yet" in page.content
    _import(client, record)
    with system_access("t"):
        assert list(Lot.objects.order_by("number").values_list("number", flat=True)) == [41, 42]
        assert not Ownership.objects.exists()
    record.refresh_from_db()
    assert record.counts["homes_without_owners"] == 2


def test_a_home_still_being_built_has_no_address_yet(client, board):
    record = _upload(client, "43,,,,,")
    page = _check(client, record)
    assert _problems(page) == []
    assert b"Lot 43 (no address yet)" in page.content
    _import(client, record)
    with system_access("t"):
        lot = Lot.objects.get(number=43)
    assert not lot.has_address
    assert lot.label == "Lot 43 (no address yet)"
    assert lot.legal_label == "Lot 43 (no address yet) (Lot 43)"


def test_a_later_upload_adds_the_address_and_a_blank_never_wipes_one(client, board):
    _import(client, _upload(client, "43,,,,,", "44,147 Fictional Lane,,,,"))
    record = _upload(client, "43,145 Fictional Lane,,,,", "44,,,,,")
    page = _check(client, record)
    assert page.context["result"].addresses == {43: "145 Fictional Lane"}
    assert page.context["result"].conflicts == []
    assert b"No owner yet: address added" in page.content
    _import(client, record)
    with system_access("t"):
        assert Lot.objects.get(number=43).street_address == "145 Fictional Lane"
        assert Lot.objects.get(number=44).street_address == "147 Fictional Lane"


def test_owner_columns_need_the_name_and_date_as_before(client, board):
    record = _upload(client, "1,100 Fictional Lane,Pat Example,,,")
    assert _problems(_check(client, record)) == ["row 2: owner_since must be YYYY-MM-DD"]
    record = _upload(client, "1,100 Fictional Lane,,pat@example.com,2019-06-14,")
    assert "row 2: owner_name is empty" in _problems(_check(client, record))
    record = _upload(client, "1,,Pat Example,,2019-06-14,")
    assert "row 2: street_address is empty" in _problems(_check(client, record))


def test_a_home_with_both_an_empty_row_and_owner_rows_is_refused(client, board):
    record = _upload(
        client,
        "1,100 Fictional Lane,,,,",
        "1,100 Fictional Lane,Pat Example,,2019-06-14,",
    )
    problems = _problems(_check(client, record))
    assert problems == [
        "lot 1: row 2 lists the home with no owner, but other rows list its owners: keep "
        "either the row without an owner or the owner rows"
    ]
    record.refresh_from_db()
    assert record.imported_at is None


def test_a_collection_stage_needs_an_owner(client, board):
    header = HEADER + ",collection_stage,last_notice_on,collection_citation"
    record = _upload(client, "1,100 Fictional Lane,,,,,first,2026-10-01,Old log", header=header)
    assert "row 2: a collection stage needs the home's owner" in _problems(_check(client, record))


def test_owners_added_later_are_a_normal_import_onto_the_empty_home(client, board):
    _import(client, _upload(client, "41,141 Fictional Lane,,,,"))
    record = _upload(client, "41,141 Fictional Lane,Pat Example,pat@example.com,2026-11-01,")
    page = _check(client, record)
    assert page.context["result"].fill == {41: page.context["result"].lots[41]["owners"]}
    assert b"Existing home: owners added" in page.content
    _import(client, record)
    with system_access("t"):
        ownership = Ownership.objects.active().get(lot__number=41)
    assert ownership.person.display_name == "Pat Example"
    assert ownership.start_date.isoformat() == "2026-11-01"


def test_an_empty_row_for_a_home_with_owners_changes_nothing(client, board):
    lot = LotFactory(number=1, street_address="100 Fictional Lane")
    owner = make_member(lots=[lot])
    record = _upload(client, "1,100 Fictional Lane,,,,")
    page = _check(client, record)
    assert [c.field for c in page.context["result"].conflicts] == ["owners"]
    assert page.context["nothing_to_do"]
    with system_access("t"):
        assert Ownership.objects.active().get(lot=lot).person.user == owner


def test_homes_without_owners_round_trip_through_the_export(client, board):
    _import(client, _upload(client, "41,141 Fictional Lane,,,,", "43,,,,,"))
    body = client.get(reverse("register_export", args=["csv"])).content
    rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
    assert rows[1] == ["41", "141 Fictional Lane"] + [""] * (len(ri.ALL_COLUMNS) - 2)
    assert rows[2] == ["43", ""] + [""] * (len(ri.ALL_COLUMNS) - 2)
    for fmt in ("csv", "xlsx"):
        data = client.get(reverse("register_export", args=[fmt])).content
        client.post(
            reverse("register_import"), {"file": SimpleUploadedFile(f"register.{fmt}", data)}
        )
        page = _check(client, RegisterImport.objects.latest("id"))
        assert page.context["result"].ok, _problems(page)
        assert page.context["nothing_to_do"]
        assert b"Nothing to change" in page.content


def test_instruction_sheet_explains_joint_owners_and_homes_without_owners():
    text = " ".join(t for _c, _r, t in ri.INSTRUCTIONS) + " ".join(ri.INSTRUCTION_NOTES)
    assert "no owner yet" in text
    assert "share one email" in text
    assert "Lane or Ln" in text
    required = {c: r for c, r, _t in ri.INSTRUCTIONS}
    assert required["owner_name"] == "Required with an owner"


def test_no_letter_for_a_home_with_no_address_and_no_mailing_address(board):
    from comms import papermail
    from community import services as community
    from core.policy import SYSTEM

    lot = LotFactory(number=43, street_address="")
    with system_access("t"):
        person = Person.objects.create(display_name="Pat Example")
    community.record_ownership(
        person=person, lot=lot, start_date=datetime.date(2026, 1, 5), actor=SYSTEM
    )
    groups = papermail.who_gets_paper(everyone=True, lot_id=lot.pk)
    assert groups and not groups[0]["address"].strip()
    with pytest.raises(papermail.PaperMailError, match=r"Lot 43 \(no address yet\)"):
        papermail.create_mailing(
            actor=board,
            defaults={},
            subject="Hello",
            body="A letter.",
            everyone=True,
            lot_id=lot.pk,
        )
    # With a mailing address of their own, the letter goes there.
    community.record_imported_contact(
        person,
        mailing={"street": "PO Box 5", "city": "Exampleton", "state": "PA", "zip": "19000"},
        actor=SYSTEM,
    )
    papermail.refuse_unaddressed(papermail.who_gets_paper(everyone=True, lot_id=lot.pk))
