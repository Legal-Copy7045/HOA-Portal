"""Import home neighbors (D176, owner 2026-12-07): each home's left and
right neighbors and other affected homes from a spreadsheet, with the
register import's upload, scan, check, conflicts, Import and done pages.
All data here is fictional."""

from __future__ import annotations

import csv
import datetime
import io

import openpyxl
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from arc import neighbor_import as ni
from arc import services as arc
from arc import signoffs
from arc.models import ArcState, LotNeighbor, NeighborImport, SignoffRequest
from audit.models import AuditEvent
from community.models import Account, Person, Role
from community.tests.factories import LotFactory, UserFactory, enroll_totp, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from documents.models import ScanResult

pytestmark = pytest.mark.django_db

HEADER = "lot,left_neighbor,right_neighbor,also_affected"


@pytest.fixture(autouse=True)
def clean_scan(monkeypatch):
    monkeypatch.setattr(ni, "scan", lambda f: (ScanResult.CLEAN, "test"))


@pytest.fixture
def lots():
    """Eight fictional homes, lots 1 to 8."""
    return {
        n: LotFactory(number=n, street_address=f"{100 + 2 * n} Fictional Lane") for n in range(1, 9)
    }


@pytest.fixture
def board(client):
    user = make_member(board=True)
    client.force_login(user)
    return user


def _csv(text: str, name: str = "neighbors.csv") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, text.encode("utf-8"), content_type="text/csv")


def _rows(*rows: str) -> SimpleUploadedFile:
    return _csv("\n".join([HEADER, *rows]) + "\n")


def _upload(client, upload):
    return client.post(reverse("arc_neighbor_import"), {"file": upload})


def _record() -> NeighborImport:
    return NeighborImport.objects.latest("id")


def _check_page(client, record=None):
    record = record or _record()
    return client.get(reverse("arc_neighbor_import_detail", args=[record.pk]))


def _import(client, record=None, **choices):
    record = record or _record()
    page = _check_page(client, record)
    data = {"expect": page.context["fingerprint"], **choices}
    return client.post(reverse("arc_neighbor_import_run", args=[record.pk]), data)


def _sides(lot) -> dict:
    sides = signoffs.neighbor_sides(lot)
    return {
        "left": sides["left"].number if sides["left"] else None,
        "right": sides["right"].number if sides["right"] else None,
        "other": sorted(o.number for o in sides["other"]),
    }


# --- Templates --------------------------------------------------------------------------


def test_templates_have_the_four_columns_and_instructions(client, board):
    response = client.get(reverse("arc_neighbor_template", args=["csv"]))
    assert response.status_code == 200
    assert response["Cache-Control"] == "private, no-store"
    text = response.content.decode("utf-8-sig")
    assert text.splitlines()[0] == HEADER
    response = client.get(reverse("arc_neighbor_template", args=["xlsx"]))
    book = openpyxl.load_workbook(io.BytesIO(response.content))
    assert book.sheetnames == ["Home neighbors", "Instructions"]
    header = [c.value for c in book["Home neighbors"][1]]
    assert header == ni.COLUMNS
    notes = " ".join(str(c.value) for row in book["Instructions"].iter_rows() for c in row)
    assert "also_affected" in notes and "EXAMPLE" in notes


def test_the_template_uploaded_as_it_is_is_refused_for_its_example_rows(client, board, lots):
    _upload(client, SimpleUploadedFile("t.csv", ni.template_csv(), content_type="text/csv"))
    page = _check_page(client)
    problems = page.context["result"].problems
    assert len(problems) == 2
    assert all("EXAMPLE" in p.message for p in problems)
    assert "fingerprint" not in page.context or not page.context["result"].ok


# --- Filling in homes with no neighbors -------------------------------------------------


def test_homes_with_no_neighbors_are_set_and_the_headline_counts(client, board, lots):
    signoffs.set_neighbors(lots[5], left=lots[4], right=lots[6], actor=board)
    _upload(client, _rows("1,,2,", "2,1,3,7; 8", "3,2,4,7 8", "5,4,6,"))
    page = _check_page(client)
    assert page.status_code == 200
    counts = page.context["counts"]
    assert counts["homes_set"] == 3
    assert counts["neighbors_added"] == 1 + 4 + 4
    assert counts["unchanged"] == 1
    assert counts["conflicts"] == 0
    text = page.content.decode()
    assert "Homes to set" in text and "Neighbors to add" in text and "Unchanged" in text
    response = _import(client)
    assert response.status_code == 302
    assert _sides(lots[1]) == {"left": None, "right": 2, "other": []}
    assert _sides(lots[2]) == {"left": 1, "right": 3, "other": [7, 8]}
    assert _sides(lots[3]) == {"left": 2, "right": 4, "other": [7, 8]}
    assert _sides(lots[5]) == {"left": 4, "right": 6, "other": []}
    # Through the service: its per-home audit, then one count-only event.
    assert AuditEvent.objects.filter(action="arc.neighbors_set").count() == 1 + 3
    event = AuditEvent.objects.get(action="arc.neighbors_imported")
    assert event.metadata == {
        "rows": 4,
        "homes_set": 3,
        "neighbors_added": 9,
        "unchanged": 1,
        "conflicts": 0,
        "changed": 0,
    }
    done = _check_page(client)
    assert done.templates[0].name == "arc/neighbor_import_done.html"
    assert b"Home neighbors imported" in done.content


def test_a_side_with_none_recorded_is_filled_in(client, board, lots):
    signoffs.set_neighbors(lots[2], left=lots[1], actor=board)
    _upload(client, _rows("2,1,3,"))
    page = _check_page(client)
    assert page.context["counts"]["homes_set"] == 1
    assert page.context["counts"]["neighbors_added"] == 1
    _import(client)
    assert _sides(lots[2]) == {"left": 1, "right": 3, "other": []}


def test_also_affected_takes_commas_semicolons_and_spaces(client, board, lots):
    _upload(client, _rows('4,3,5,"6, 7;8"'))
    _import(client)
    assert _sides(lots[4])["other"] == [6, 7, 8]


def test_homes_not_in_the_file_keep_their_neighbors(client, board, lots):
    signoffs.set_neighbors(lots[7], left=lots[6], right=lots[8], actor=board)
    _upload(client, _rows("1,,2,"))
    _import(client)
    assert _sides(lots[7]) == {"left": 6, "right": 8, "other": []}


# --- Problems per row -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("row", "column", "words"),
    [
        ("99,1,2,", "lot", "there is no lot 99"),
        ("1,99,2,", "left_neighbor", "there is no lot 99"),
        ("1,2,3,99", "also_affected", "there is no lot 99"),
        ("1,1,2,", "left_neighbor", "lot 1 is listed as its own neighbor"),
        ("1,2,3,1", "also_affected", "lot 1 is listed as its own neighbor"),
        ("1,2,2,", "right_neighbor", "lot 2 is both the left and the right neighbor"),
        ('1,2,3,"5, 5"', "also_affected", "lot 5 is listed twice in also_affected"),
        ('1,2,3,"2, 5"', "also_affected", "lot 2 is already the left neighbor"),
        ('1,2,3,"3"', "also_affected", "lot 3 is already the right neighbor"),
        ("one,2,3,", "lot", '"one" is not a lot number'),
        ("1,two,3,", "left_neighbor", '"two" is not a lot number'),
        ('1,2,3,"5, x"', "also_affected", '"x" is not a lot number'),
        (",2,3,", "lot", "the lot number is missing"),
    ],
)
def test_each_problem_is_listed_by_row_and_column(client, board, lots, row, column, words):
    _upload(client, _rows(row))
    page = _check_page(client)
    problems = page.context["result"].problems
    assert [(p.row, p.column) for p in problems] == [(2, column)]
    assert words in problems[0].message
    assert words in page.content.decode().replace("&quot;", '"').lower()
    assert "fingerprint" not in page.context or not page.context["result"].ok
    assert b"Import:" not in page.content


def test_a_lot_with_two_rows_is_a_problem(client, board, lots):
    _upload(client, _rows("1,,2,", "3,2,4,", "1,,3,"))
    problems = _check_page(client).context["result"].problems
    assert len(problems) == 1
    assert problems[0].row == 4
    assert "lot 1 has two rows (rows 2 and 4)" in problems[0].message


def test_a_file_with_problems_cannot_be_imported(client, board, lots):
    _upload(client, _rows("1,,2,", "2,2,3,"))
    record = _record()
    response = client.post(
        reverse("arc_neighbor_import_run", args=[record.pk]), {"expect": "anything"}
    )
    assert response.status_code == 302
    assert not LotNeighbor.objects.unscoped("test").exists()
    record.refresh_from_db()
    assert record.imported_at is None


def test_a_missing_column_is_refused(client, board, lots):
    _upload(client, _csv("lot,left_neighbor,right_neighbor\n1,,2\n"))
    page = _check_page(client)
    assert "Missing column(s): also_affected" in page.context["read_error"]


# --- Conflicts with what's recorded -----------------------------------------------------


@pytest.fixture
def recorded(board, lots):
    signoffs.set_neighbors(lots[2], left=lots[1], right=lots[3], others=[lots[7]], actor=board)


def test_a_conflict_shows_both_values_and_keeps_the_portals_by_default(
    client, board, lots, recorded
):
    _upload(client, _rows('2,1,4,"7, 8"'))
    page = _check_page(client)
    conflicts = page.context["result"].conflicts
    assert [(c.lot, c.side) for c in conflicts] == [(2, "right"), (2, "other")]
    right = conflicts[0]
    assert right.portal == "106 Fictional Lane (Lot 3)"
    assert right.file == "108 Fictional Lane (Lot 4)"
    text = page.content.decode().replace("&#x27;", "'")
    assert "Keep the portal's (recommended: it is the up-to-date record)" in text
    assert "Use the file's" in text
    assert 'value="keep" checked' in text
    assert page.context["counts"]["homes_set"] == 0
    _import(client)
    assert _sides(lots[2]) == {"left": 1, "right": 3, "other": [7]}
    record = _record()
    assert record.counts["kept"] == 2 and record.counts["changed"] == 0
    done = _check_page(client)
    assert b"Kept the portal" in done.content


def test_use_the_files_changes_that_side_only(client, board, lots, recorded):
    _upload(client, _rows('2,1,4,"7, 8"'))
    _import(client, **{"choice-2-right": "file", "choice-2-other": "keep"})
    assert _sides(lots[2]) == {"left": 1, "right": 4, "other": [7]}
    event = AuditEvent.objects.get(action="arc.neighbors_imported")
    assert event.metadata["changed"] == 1 and event.metadata["conflicts"] == 2
    _check_page(client)  # the done page
    assert _record().counts["conflict_list"] == [
        [2, "Right neighbor", "changed"],
        [2, "Also affected", "kept"],
    ]


def test_a_blank_side_in_the_file_is_a_conflict_with_a_recorded_one(client, board, lots, recorded):
    _upload(client, _rows("2,1,,7"))
    conflicts = _check_page(client).context["result"].conflicts
    assert [(c.side, c.portal, c.file) for c in conflicts] == [
        ("right", "106 Fictional Lane (Lot 3)", "")
    ]
    _import(client, **{"choice-2-right": "file"})
    assert _sides(lots[2]) == {"left": 1, "right": None, "other": [7]}


def test_choices_that_would_list_a_home_twice_are_refused(client, board, lots, recorded):
    # The file swaps the sides: using only one of them would repeat a home.
    _upload(client, _rows("2,3,1,7"))
    response = _import(client, **{"choice-2-left": "file", "choice-2-right": "keep"})
    assert response.status_code == 302
    assert _sides(lots[2]) == {"left": 1, "right": 3, "other": [7]}
    assert _record().imported_at is None
    _import(client, **{"choice-2-left": "file", "choice-2-right": "file"})
    assert _sides(lots[2]) == {"left": 3, "right": 1, "other": [7]}


def test_the_portal_changing_after_the_check_asks_for_a_new_check(client, board, lots):
    _upload(client, _rows("1,,2,"))
    page = _check_page(client)
    signoffs.set_neighbors(lots[1], right=lots[3], actor=board)
    response = client.post(
        reverse("arc_neighbor_import_run", args=[_record().pk]),
        {"expect": page.context["fingerprint"]},
    )
    assert response.status_code == 302
    assert _sides(lots[1]) == {"left": None, "right": 3, "other": []}
    assert _record().imported_at is None


def test_a_file_is_imported_once(client, board, lots):
    _upload(client, _rows("1,,2,"))
    page = _check_page(client)
    expect = page.context["fingerprint"]
    url = reverse("arc_neighbor_import_run", args=[_record().pk])
    client.post(url, {"expect": expect})
    client.post(url, {"expect": expect})
    assert AuditEvent.objects.filter(action="arc.neighbors_imported").count() == 1


# --- The current neighbors, round trip --------------------------------------------------


def test_the_current_neighbors_download_round_trips_to_nothing_to_change(
    client, board, lots, recorded
):
    signoffs.set_neighbors(lots[5], others=[lots[1], lots[8]], actor=board)
    response = client.get(reverse("arc_neighbor_export", args=["csv"]))
    assert response.status_code == 200
    assert response["Cache-Control"] == "private, no-store"
    body = response.content
    rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
    assert rows[0] == ni.COLUMNS
    assert ["2", "1", "3", "7"] in rows
    assert ["5", "", "", "1, 8"] in rows
    assert ["1", "", "", ""] in rows
    assert len(rows) == 1 + 8
    event = AuditEvent.objects.get(action="arc.neighbors_exported")
    assert event.metadata == {"rows": 8, "kind": "csv"}
    _upload(client, SimpleUploadedFile("current.csv", body, content_type="text/csv"))
    page = _check_page(client)
    assert page.context["nothing_to_do"]
    assert page.context["counts"]["unchanged"] == 8
    assert b"Nothing to change" in page.content
    assert b'id="neighbor-import-form"' not in page.content


def test_the_excel_download_round_trips_too(client, board, lots, recorded):
    response = client.get(reverse("arc_neighbor_export", args=["xlsx"]))
    assert response.status_code == 200
    upload = SimpleUploadedFile("current.xlsx", response.content, content_type=ni.XLSX_TYPE)
    _upload(client, upload)
    page = _check_page(client)
    assert page.context["result"].ok
    assert page.context["nothing_to_do"]


# --- Open requests keep their locked neighbors ------------------------------------------


def test_open_requests_keep_their_locked_neighbors(client, board, lots):
    applicant = make_member(lots=[lots[2]])
    signoffs.set_neighbors(lots[2], left=lots[1], right=lots[3], actor=board)
    req = arc.create_request(
        lot=lots[2], title="Rear fence", description="4 ft aluminum", actor=applicant
    )
    assert req.state == ArcState.DRAFT
    with system_access("t"):
        before = sorted(
            SignoffRequest.objects.filter(arc_request=req).values_list("lot__number", "locked")
        )
    assert before == [(1, True), (3, True)]
    _upload(client, _rows("2,1,4,"))
    page = _check_page(client)
    assert page.context["result"].open_requests == [2]
    note = page.content.decode()
    assert "keep the neighbors they were sent to" in note
    _import(client, **{"choice-2-right": "file"})
    assert _sides(lots[2]) == {"left": 1, "right": 4, "other": []}
    with system_access("t"):
        after = sorted(
            SignoffRequest.objects.filter(arc_request=req).values_list("lot__number", "locked")
        )
    assert after == before
    # A request started after the import gets the new neighbors.
    later = arc.create_request(lot=lots[2], title="Shed", description="8x10", actor=applicant)
    with system_access("t"):
        new = sorted(
            SignoffRequest.objects.filter(arc_request=later).values_list("lot__number", flat=True)
        )
    assert new == [1, 4]


def test_no_open_request_note_when_none_is_open(client, board, lots):
    _upload(client, _rows("2,1,3,"))
    page = _check_page(client)
    assert page.context["result"].open_requests == []
    assert b"open-requests" not in page.content


# --- Who may use it ---------------------------------------------------------------------


def _manager():
    return make_member(roles=[Role.MANAGER])


def _sysadmin():
    return make_member(roles=[Role.SYSADMIN])


def _owner():
    return make_member(lots=[LotFactory()])


def _arc_reviewer():
    return make_member(roles=[Role.ARC_REVIEWER], lots=[LotFactory()])


def _tenant():
    from community import services
    from community.models import ContactKind

    lot = LotFactory()
    make_member(lots=[lot])
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    user = UserFactory()
    person = services.record_person(display_name="Tenant person", actor=SYSTEM)
    with system_access("t"):
        Person.objects.filter(pk=person.pk).update(user=user)
    enroll_totp(user)
    services.add_account_contact(account, person=person, kind=ContactKind.TENANT, actor=SYSTEM)
    return user


@pytest.mark.parametrize("who", [_manager, _sysadmin, _owner, _arc_reviewer, _tenant])
def test_only_the_board_may_import_export_or_see_the_file(client, lots, who):
    board_user = make_member(board=True)
    record = ni.upload(_rows("1,,2,"), actor=board_user)
    client.force_login(who())
    for name, method in [
        ("arc_neighbor_import", "get"),
        ("arc_neighbor_import", "post"),
        ("arc_neighbor_template", "get"),
        ("arc_neighbor_export", "get"),
        ("arc_neighbor_import_detail", "get"),
        ("arc_neighbor_import_file", "get"),
        ("arc_neighbor_import_run", "post"),
        ("arc_neighbor_import_rescan", "post"),
        ("arc_neighbor_import_remove", "post"),
    ]:
        if name in ("arc_neighbor_template", "arc_neighbor_export"):
            url = reverse(name, args=["xlsx"])
        elif name == "arc_neighbor_import":
            url = reverse(name)
        else:
            url = reverse(name, args=[record.pk])
        response = getattr(client, method)(url, {"expect": "x"} if method == "post" else None)
        assert response.status_code == 403, (who.__name__, name)
    record.refresh_from_db()
    assert record.has_file and record.imported_at is None
    assert not LotNeighbor.objects.unscoped("test").exists()
    assert not AuditEvent.objects.filter(action="arc.neighbors_exported").exists()


def test_the_services_refuse_anyone_but_the_board(lots):
    from django.core.exceptions import PermissionDenied

    board_user = make_member(board=True)
    record = ni.upload(_rows("1,,2,"), actor=board_user)
    expect = ni.check(ni.load(record)).fingerprint()
    for user in (_manager(), _sysadmin(), _owner()):
        with pytest.raises(PermissionDenied):
            ni.upload(_rows("1,,2,"), actor=user)
        with pytest.raises(PermissionDenied):
            ni.run_import(record, expect=expect, actor=user)
        with pytest.raises(PermissionDenied):
            ni.export_rows(actor=user)
        with pytest.raises(PermissionDenied):
            ni.remove_file(record, actor=user)
    assert not LotNeighbor.objects.unscoped("test").exists()


def test_another_board_members_upload_is_imported_as_the_one_pressing_import(client, lots):
    uploader = make_member(board=True)
    record = ni.upload(_rows("1,,2,"), actor=uploader)
    other = make_member(board=True)
    client.force_login(other)
    _import(client, record)
    record.refresh_from_db()
    assert record.imported_by == other
    assert AuditEvent.objects.get(action="arc.neighbors_imported").actor_id == other.pk


def test_anonymous_visitors_go_to_sign_in(client, lots):
    record = ni.upload(_rows("1,,2,"), actor=make_member(board=True))
    for url in (
        reverse("arc_neighbor_import"),
        reverse("arc_neighbor_template", args=["csv"]),
        reverse("arc_neighbor_export", args=["csv"]),
        reverse("arc_neighbor_import_detail", args=[record.pk]),
        reverse("arc_neighbor_import_file", args=[record.pk]),
    ):
        response = client.get(url)
        assert response.status_code == 302
        assert response["Location"].startswith(reverse("account_login"))


# --- The upload: limits, scan, private file ---------------------------------------------


def test_an_infected_file_is_refused_and_audited(client, board, lots, monkeypatch):
    monkeypatch.setattr(ni, "scan", lambda f: (ScanResult.INFECTED, "test"))
    response = _upload(client, _rows("1,,2,"))
    assert response.status_code == 400
    assert b"malware scanner" in response.content
    assert not NeighborImport.objects.exists()
    assert AuditEvent.objects.filter(action="arc.neighbors_upload_blocked").exists()


def test_a_file_waiting_for_the_scanner_cannot_be_checked(client, board, lots, monkeypatch):
    monkeypatch.setattr(ni, "scan", lambda f: (ScanResult.ERROR, "test"))
    _upload(client, _rows("1,,2,"))
    page = _check_page(client)
    assert "result" not in page.context
    assert b"Check again" in page.content
    monkeypatch.setattr(ni, "scan", lambda f: (ScanResult.CLEAN, "test"))
    client.post(reverse("arc_neighbor_import_rescan", args=[_record().pk]))
    assert _check_page(client).context["result"].ok


def test_macro_workbooks_and_other_types_are_refused(client, board, lots):
    response = _upload(client, SimpleUploadedFile("n.xlsm", b"PK\x03\x04", content_type="x"))
    assert response.status_code == 400
    response = _upload(client, SimpleUploadedFile("n.txt", b"lot\n1\n", content_type="text/plain"))
    assert response.status_code == 400
    assert not NeighborImport.objects.exists()


def test_a_file_over_the_limit_is_refused(client, board, lots, settings):
    from community import register_import as ri

    big = HEADER + "\n" + ("1,,2,\n" * (ri.MAX_BYTES // 6 + 10))
    response = _upload(client, _csv(big))
    assert response.status_code in (400, 413)
    assert not NeighborImport.objects.exists()


def test_the_stored_file_is_private_and_can_be_deleted(client, board, lots):
    _upload(client, _rows("1,,2,"))
    record = _record()
    assert record.file.name.startswith("neighbor-imports/")
    response = client.get(reverse("arc_neighbor_import_file", args=[record.pk]))
    assert response.status_code == 200
    assert response["Cache-Control"] == "private, no-store"
    client.post(reverse("arc_neighbor_import_remove", args=[record.pk]))
    record.refresh_from_db()
    assert not record.has_file
    assert client.get(reverse("arc_neighbor_import_file", args=[record.pk])).status_code == 404
    with pytest.raises(PermissionError):
        record.delete()


def test_old_files_are_removed_by_the_nightly_task(lots):
    from community.tasks import register_import_files

    record = ni.upload(_rows("1,,2,"), actor=make_member(board=True))
    NeighborImport.objects.filter(pk=record.pk).update(
        uploaded_at=timezone.now() - datetime.timedelta(days=60)
    )
    assert register_import_files(0) >= 1
    record.refresh_from_db()
    assert not record.has_file
    event = AuditEvent.objects.get(action="arc.neighbors_file_removed")
    assert event.metadata == {"reason": "retention"}


def test_audit_holds_counts_only(client, board, lots):
    _upload(client, _rows("1,,2,"))
    _import(client)
    for event in AuditEvent.objects.filter(action__startswith="arc.neighbors_"):
        assert "Fictional" not in str(event.metadata)
        assert set(event.metadata) <= {
            "rows",
            "homes_set",
            "neighbors_added",
            "unchanged",
            "conflicts",
            "changed",
            "kind",
            "scan",
            "size",
            "lot_id",
            "count",
            "reason",
        }


# --- Where to find it -------------------------------------------------------------------


def test_home_neighbors_page_and_the_setup_guide_link_to_the_import(client, board, lots):
    page = client.get(reverse("arc_neighbors"))
    assert reverse("arc_neighbor_import").encode() in page.content
    step = client.get(reverse("setup_step", args=["arc"]))
    assert step.status_code == 200
    assert b"Import home neighbors" in step.content
    assert reverse("arc_neighbor_import").encode() in step.content
