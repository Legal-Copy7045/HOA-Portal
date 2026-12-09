"""The current register and per-field conflicts (D54 addendum, owner
2026-12-07): "Download the current register" in the template's format, an
unedited re-upload changes nothing, and each conflict starts at "Keep the
portal's" with "Use the file's" only where safe, through the field's own
service. All data here is fictional."""

from __future__ import annotations

import csv
import io
import json
import time

import openpyxl
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from audit.models import AuditEvent
from community import register_import as ri
from community import services
from community.models import (
    ContactMethod,
    ContactMethodKind,
    ContactProfile,
    Lot,
    Ownership,
    OwnershipType,
    Person,
    RegisterImport,
    Role,
)
from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from documents.models import ScanResult

pytestmark = pytest.mark.django_db

HEADER = ",".join(ri.ALL_COLUMNS)


@pytest.fixture(autouse=True)
def clean_scan(monkeypatch):
    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.CLEAN, "test"))


def _fresh(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


@pytest.fixture
def board(client):
    user = make_member(board=True)
    _fresh(client, user)
    return user


def _owner(lot, name, email="", *, kind=OwnershipType.SOLE, since=300):
    with system_access("test setup"):
        person = Person.objects.create(display_name=name, email=email)
    services.record_ownership(
        person=person, lot=lot, start_date=days_ago(since), ownership_type=kind, actor=SYSTEM
    )
    return person


@pytest.fixture
def community():
    """Fictional homes: a sole owner with a US phone and a mailing address,
    joint owners (one with a foreign phone), a home sold since (the former
    owner left out), a signed-up owner and a home with no owner."""
    lot1 = LotFactory(number=1, street_address="100 Fictional Lane")
    lot2 = LotFactory(number=2, street_address="102 Fictional Lane")
    lot3 = LotFactory(number=3, street_address="104 Fictional Lane")
    lot4 = LotFactory(number=4, street_address="106 Fictional Lane")
    LotFactory(number=5, street_address="108 Fictional Lane")
    pat = _owner(lot1, "Pat Imaginary", "pat.i@example.com")
    services.record_imported_contact(
        pat,
        phone="215-555-0100",
        mailing={"street": "PO Box 100", "city": "Exampleton", "state": "PA", "zip": "19000"},
        actor=SYSTEM,
    )
    sam = _owner(lot2, "Sam Madeup", "sam.m@example.com", kind=OwnershipType.JOINT)
    alex = _owner(lot2, "Alex Madeup", kind=OwnershipType.JOINT)
    services.record_imported_contact(alex, phone="+44 20 7946 0000", actor=SYSTEM)
    former = _owner(lot3, "Lee Former", "lee.f@example.com", since=900)
    with system_access("t"):
        robin = Person.objects.create(display_name="Robin Newcomer")
    services.transfer_lot(lot3, new_owners=[robin], transfer_date=days_ago(30), actor=SYSTEM)
    member = make_member(lots=[lot4], email="member.own@example.com")
    with system_access("t"):
        Person.objects.filter(user=member).update(
            display_name="Kim Member", email="member.own@example.com"
        )
    return {"pat": pat, "sam": sam, "alex": alex, "former": former, "robin": robin}


def _csv_rows(body: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))


def _upload_bytes(client, data: bytes, name: str):
    client.post(reverse("register_import"), {"file": SimpleUploadedFile(name, data)})
    return RegisterImport.objects.latest("id")


def _check(client, record):
    return client.get(reverse("register_import_detail", args=[record.pk]))


def _import(client, record, choices=None):
    expect = _check(client, record).context["fingerprint"]
    return client.post(
        reverse("register_import_run", args=[record.pk]),
        {"expect": expect, **(choices or {})},
    )


# --- The export ---------------------------------------------------------------------------


def test_the_export_is_the_template_format_with_every_current_owner(client, board, community):
    response = client.get(reverse("register_export", args=["csv"]))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    assert response["Cache-Control"] == "private, no-store"
    assert response["Content-Disposition"].startswith('attachment; filename="register-')
    rows = _csv_rows(response.content)
    assert rows[0] == ri.ALL_COLUMNS
    assert _csv_rows(ri.template_csv())[0] == rows[0]
    body = rows[1:]
    by_name = {r[2]: r for r in body}
    assert set(by_name) >= {"Pat Imaginary", "Sam Madeup", "Alex Madeup", "Robin Newcomer"}
    assert "Lee Former" not in by_name  # former owners are left out
    # A home with no owner yet is one row with the owner columns empty.
    assert [r for r in body if r[0] == "5"] == [["5", "108 Fictional Lane"] + [""] * 13]
    pat = by_name["Pat Imaginary"]
    assert pat[:6] == [
        "1",
        "100 Fictional Lane",
        "Pat Imaginary",
        "pat.i@example.com",
        pat[4],
        "sole",
    ]
    assert pat[6] == "(215) 555-0100"
    assert pat[7:11] == ["PO Box 100", "Exampleton", "PA", "19000"]
    assert pat[11:] == ["", "", "", ""]  # collection columns empty; never chose delivery
    assert by_name["Sam Madeup"][5] == by_name["Alex Madeup"][5] == "joint"
    assert by_name["Alex Madeup"][6] == "'+442079460000"  # formula-safe
    with system_access("t"):
        event = AuditEvent.objects.get(action="register.exported")
    assert event.metadata == {"rows": len(body), "kind": "csv"}
    assert "@" not in json.dumps(event.metadata)


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
def test_an_unedited_export_uploaded_again_changes_nothing(client, board, community, fmt):
    body = client.get(reverse("register_export", args=[fmt])).content
    if fmt == "xlsx":
        workbook = openpyxl.load_workbook(io.BytesIO(body))
        assert workbook.sheetnames == ["Register", "Instructions"]
        assert [c.value for c in workbook["Register"][1]] == ri.ALL_COLUMNS
    with system_access("t"):
        before = (
            Lot.objects.count(),
            Person.objects.count(),
            Ownership.objects.count(),
            ContactMethod.objects.count(),
        )
    record = _upload_bytes(client, body, f"register.{fmt}")
    page = _check(client, record)
    result = page.context["result"]
    assert result.ok, [str(p) for p in result.problems]
    assert result.conflicts == [] and result.emails == []
    assert page.context["nothing_to_do"]
    assert b"Nothing to change" in page.content
    with system_access("t"):
        after = (
            Lot.objects.count(),
            Person.objects.count(),
            Ownership.objects.count(),
            ContactMethod.objects.count(),
        )
    assert before == after


@pytest.mark.parametrize("who", ["manager", "owner", "sysadmin", "arc"])
def test_only_the_board_downloads_the_register(client, community, who):
    roles = {"manager": [Role.MANAGER], "sysadmin": [Role.SYSADMIN], "arc": [Role.ARC_REVIEWER]}
    user = make_member(lots=[LotFactory()] if who == "owner" else [], roles=roles.get(who, []))
    _fresh(client, user)
    for fmt in ("csv", "xlsx"):
        response = client.get(reverse("register_export", args=[fmt]))
        assert response.status_code in (403, 404)
        assert b"pat.i@example.com" not in response.content
    with system_access("t"):
        assert not AuditEvent.objects.filter(action="register.exported").exists()


def test_the_import_page_offers_the_download(client, board, community):
    page = client.get(reverse("register_import"))
    assert reverse("register_export", args=["xlsx"]).encode() in page.content
    assert b"Download the current register" in page.content


# --- Per-field conflicts: keep by default, use the file's where safe --------------------


def _edited(client, edit) -> RegisterImport:
    rows = _csv_rows(client.get(reverse("register_export", args=["csv"])).content)
    for row in rows[1:]:
        edit(row)
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return _upload_bytes(client, out.getvalue().encode(), "register.csv")


def _conflict(page, field):
    found = [c for c in page.context["result"].conflicts if c.field == field]
    assert len(found) == 1, page.context["result"].conflicts
    return found[0]


def _address(lot_number):
    with system_access("t"):
        return Lot.objects.get(number=lot_number).street_address


def _phones(person):
    with system_access("t"):
        return set(
            ContactMethod.objects.filter(person=person, kind=ContactMethodKind.PHONE).values_list(
                "value", flat=True
            )
        )


def _mailing(person):
    with system_access("t"):
        return ContactProfile.objects.get(person=person).mail_street


def _type(person):
    with system_access("t"):
        return Ownership.objects.active().get(person=person).ownership_type


def _email(person):
    with system_access("t"):
        return Person.objects.get(pk=person.pk).email


CASES = {
    # field: (edit a row, the portal's value now, the file's, read it back)
    "street_address": (
        lambda r: r[0] == "1" and r.__setitem__(1, "100 Fictional Lane East"),
        lambda w: _address(1),
        "100 Fictional Lane",
        "100 Fictional Lane East",
    ),
    "email": (
        lambda r: r[2] == "Pat Imaginary" and r.__setitem__(3, "pat.new@example.com"),
        lambda w: _email(w["pat"]),
        "pat.i@example.com",
        "pat.new@example.com",
    ),
    "phone": (
        lambda r: r[2] == "Pat Imaginary" and r.__setitem__(6, "(610) 555-0199"),
        lambda w: "+16105550199" in _phones(w["pat"]),
        False,
        True,
    ),
    "mailing": (
        lambda r: r[2] == "Pat Imaginary" and r.__setitem__(7, "PO Box 200"),
        lambda w: _mailing(w["pat"]),
        "PO Box 100",
        "PO Box 200",
    ),
    "ownership_type": (
        lambda r: r[2] in ("Sam Madeup",) and r.__setitem__(5, "trust"),
        lambda w: _type(w["sam"]),
        "joint",
        "trust",
    ),
}


@pytest.mark.parametrize("field", list(CASES))
def test_each_conflict_keeps_the_portals_by_default(client, board, community, field):
    edit, read, portal, _file = CASES[field]
    record = _edited(client, edit)
    page = _check(client, record)
    conflict = _conflict(page, field)
    assert conflict.choice
    html = page.content.decode()
    assert f'name="choice-{conflict.key}" value="keep" checked' in html
    assert "Keep the portal's (recommended: it is the up-to-date record)" in html
    assert not page.context["nothing_to_do"]
    _import(client, record)  # no choice posted
    assert read(community) == portal
    record.refresh_from_db()
    assert record.counts["conflict_list"][0][3] == "kept"
    with system_access("t"):
        applied = AuditEvent.objects.get(action="register.changes_applied")
    assert applied.metadata["kept"] == 1 and applied.metadata[field] == 0


@pytest.mark.parametrize("field", list(CASES))
def test_each_conflict_can_use_the_files(client, board, community, field):
    edit, read, _portal, file = CASES[field]
    record = _edited(client, edit)
    conflict = _conflict(_check(client, record), field)
    response = _import(client, record, {f"choice-{conflict.key}": "file"})
    assert response.status_code == 302
    assert read(community) == file
    record.refresh_from_db()
    assert record.imported_at is not None
    assert record.counts["changed"] == 1
    assert record.counts["conflict_list"][0][3] == "changed"
    with system_access("t"):
        applied = AuditEvent.objects.get(action="register.changes_applied")
    assert applied.metadata[field] == 1 and applied.metadata["kept"] == 0
    text = json.dumps(applied.metadata) + json.dumps(record.counts)
    assert "@" not in text and "Fictional" not in text and "PO Box" not in text
    done = _check(client, record)
    assert b"Changed to the file" in done.content


def test_using_the_files_contact_details_asks_for_a_fresh_check(client, community):
    member = make_member(board=True)
    client.force_login(member)  # signed in, no check just now
    record = _edited(client, CASES["email"][0])
    conflict = _conflict(_check(client, record), "email")
    response = _import(client, record, {f"choice-{conflict.key}": "file"})
    assert response.status_code == 302
    assert "reauthenticate" in response["Location"]
    record.refresh_from_db()
    assert record.imported_at is None
    assert _email(community["pat"]) == "pat.i@example.com"


def test_the_owners_are_never_changed_by_an_import(client, board, community):
    record = _edited(client, lambda r: r[0] == "3" and r.__setitem__(2, "Lee Former"))
    page = _check(client, record)
    conflict = _conflict(page, "owners")
    assert not conflict.choice
    assert b'data-testid="conflict-transfer"' in page.content
    assert f'name="choice-{conflict.key}"'.encode() not in page.content
    _import(client, record, {f"choice-{conflict.key}": "file"})
    with system_access("t"):
        owner = Ownership.objects.active().get(lot__number=3).person_id
    assert owner == community["robin"].pk
    with pytest.raises(ri.RegisterError):
        ri._apply(conflict, actor=SYSTEM, request=None)


def test_a_signed_up_owners_email_is_never_changed(client, board, community):
    record = _edited(client, lambda r: r[2] == "Kim Member" and r.__setitem__(3, "kim@example.com"))
    page = _check(client, record)
    conflict = _conflict(page, "email")
    assert conflict.message == ri.CONFLICT_SIGNED_UP and not conflict.choice
    _import(client, record, {f"choice-{conflict.key}": "file"})
    with system_access("t"):
        assert Person.objects.get(user__email="member.own@example.com").email == (
            "member.own@example.com"
        )


def test_an_ownership_type_the_deed_rules_do_not_allow_has_no_choice(client, board, community):
    record = _edited(client, lambda r: r[2] == "Sam Madeup" and r.__setitem__(5, "sole"))
    conflict = _conflict(_check(client, record), "ownership_type")
    assert conflict.message == ri.CONFLICT_TYPE_DEED and not conflict.choice
    _import(client, record, {f"choice-{conflict.key}": "file"})
    assert _type(community["sam"]) == "joint"


def test_an_email_someone_else_has_has_no_choice(client, board, community):
    make_member(email="outsider@example.com")
    record = _edited(
        client, lambda r: r[2] == "Pat Imaginary" and r.__setitem__(3, "outsider@example.com")
    )
    conflict = _conflict(_check(client, record), "email")
    assert conflict.message == ri.CONFLICT_SOMEONE_ELSE and not conflict.choice


def test_the_importers_own_home_offers_no_choice(client, community):
    lot = LotFactory(number=9, street_address="118 Fictional Lane")
    importer = make_member(board=True, lots=[lot])
    make_member(board=True)  # two board members: not the sole board member (D177)
    _fresh(client, importer)
    record = _edited(client, lambda r: r[0] == "9" and r.__setitem__(1, "118 Fictional Lane West"))
    page = _check(client, record)
    conflict = _conflict(page, "street_address")
    assert conflict.own and not conflict.choice
    assert b"Your home: another board member decides" in page.content
    _import(client, record, {f"choice-{conflict.key}": "file"})
    assert _address(9) == "118 Fictional Lane"


def test_values_are_shown_to_the_board_only_on_the_check_page(client, board, community):
    record = _edited(client, CASES["email"][0])
    page = _check(client, record)
    assert b"pat.i@example.com" in page.content and b"pat.new@example.com" in page.content
    _import(client, record)
    with system_access("t"):
        for event in AuditEvent.objects.filter(action__startswith="register."):
            assert "@" not in json.dumps(event.metadata)


def test_the_lot_address_service_is_board_only_and_audited(board):
    lot = LotFactory(number=12, street_address="200 Fictional Lane")
    manager = make_member(roles=[Role.MANAGER])
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied
        services.set_lot_address(lot, "202 Fictional Lane", actor=manager)
    services.set_lot_address(lot, " 202  Fictional Lane ", actor=board)
    assert _address(12) == "202 Fictional Lane"
    with system_access("t"):
        event = AuditEvent.objects.get(action="lot.address_changed")
    assert event.metadata == {"lot_id": lot.pk}


@pytest.mark.parametrize(
    "value",
    [
        "  =SUM(A1)",
        "=1+1",
        "+44 20 7946 0000",
        "-x",
        "@cmd",
        "\t=x",
        "\r=x",
        "\tplain",
        "\rplain",
        " \t @x",
        "'=already quoted",
        "''=twice",
        "'plain",
        "-12.50",
        "'-12.50",
        "plain",
        "",
        chr(0xFF1D) + "1",
    ],
)
def test_the_formula_guard_round_trips_exactly(value):
    """Release review R-8: the import's reversal undoes exactly what the
    export's guard added (leading spaces, =, +, -, @, tab and CR, and a
    quote of one's own), and an exported value reads back unchanged."""
    from core.lists import safe_cell, unquote

    guarded = safe_cell(value)
    assert unquote(guarded) == value
    assert ri._unquote(guarded) == value


@pytest.mark.parametrize("value", ["  =SUM(A1)", "\t=x", "\r=x", " @x"])
def test_leading_blanks_before_a_formula_survive_an_export_and_import(value):
    from core.lists import safe_cell

    data = ri._csv_bytes([[value] + [""] * (len(ri.ALL_COLUMNS) - 1)])
    assert ri.read_csv(data).rows[0][ri.ALL_COLUMNS[0]] == value
    assert safe_cell(value).startswith("'")
