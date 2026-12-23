"""Historic data import (D129): the exchange format v1's manifest checks, safe
re-imports (same package adds nothing, an overlapping one only new rows),
corrections accepted or rejected, the spec's checks, the remembered category
mapping, no personal data, authorization, append-only records and audit.
Fictional data only."""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import zipfile

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from ledger.historic import package as pk
from ledger.historic import services
from ledger.historic.models import (
    HistoricBatch,
    HistoricCategoryMap,
    HistoricCorrection,
    HistoricRecord,
    HistoricUpload,
)
from ledger.tests import historic_helpers as h

pytestmark = pytest.mark.django_db

Q3 = ("2026-07", "2026-08", "2026-09")


@pytest.fixture
def w():
    from operations.models import ExpenseCategory

    ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Lawn care"})
    return {
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(lots=[LotFactory(street_address="1 Alpha Way")]),
    }


def _rows():
    return HistoricRecord.objects.count()


# --- Safe re-imports -------------------------------------------------------------------------


def test_reimporting_the_same_package_adds_nothing(w):
    tables = h.quarter(Q3)
    first = h.import_package(tables, "2026-07", "2026-09", w["board"])
    n = _rows()
    assert n == 18 and first.counts["new"] == 18
    second = h.upload(tables, "2026-07", "2026-09", w["board"])
    view = services.preview(second)
    assert view.totals["new"] == 0 and view.totals["skipped"] == 18
    assert view.same_file_imported == first
    batch = services.commit(second, expect=view.fingerprint(), actor=w["board"])
    assert _rows() == n
    assert batch.counts["new"] == 0 and batch.counts["skipped"] == 18
    assert not HistoricCorrection.objects.exists()


def test_an_overlapping_package_adds_only_new_rows(w):
    h.import_package(h.quarter(Q3), "2026-07", "2026-09", w["board"])
    later = h.quarter(("2026-08", "2026-09", "2026-10"))
    # Same row_ids and values for August and September as the first package:
    # rebuild those from the first so they match exactly.
    first = h.quarter(Q3)
    keep = {r[0]: r for r in first["lines"] + first["balances"]}
    for name in ("lines", "balances"):
        later[name] = [keep.get(r[0], r) for r in later[name]]
    record = h.upload(later, "2026-08", "2026-10", w["board"])
    view = services.preview(record)
    assert view.outcomes["lines"]["new"] == 4  # October's four lines
    assert view.outcomes["balances"]["new"] == 2
    assert view.totals["changed"] == 0
    # July's rows are inside the earlier package only: nothing to list here.
    assert view.totals["not_in_export"] == 0
    services.commit(record, expect=view.fingerprint(), actor=w["board"])
    assert _rows() == 18 + 6


def test_a_row_missing_from_a_later_package_is_listed_and_kept(w):
    h.import_package(h.quarter(Q3), "2026-07", "2026-09", w["board"])
    smaller = h.quarter(Q3)
    smaller["lines"] = smaller["lines"][4:]  # July's lines left out
    record = h.upload(smaller, "2026-07", "2026-09", w["board"])
    view = services.preview(record)
    assert view.outcomes["lines"]["not_in_export"] == 4
    services.commit(record, expect=view.fingerprint(), actor=w["board"])
    assert _rows() == 18  # nothing deleted


# --- Corrections -------------------------------------------------------------------------------


def _corrected(w):
    h.import_package(h.quarter(Q3), "2026-07", "2026-09", w["board"])
    changed = h.quarter(Q3)
    changed["lines"][1] = h.line("2026-07", "operating", "expense", "lawn-care", "1100.00")
    record = h.upload(changed, "2026-07", "2026-09", w["board"])
    view = services.preview(record)
    assert view.totals["changed"] == 1 and view.totals["new"] == 0
    services.commit(record, expect=view.fingerprint(), actor=w["board"])
    return HistoricCorrection.objects.get()


def test_a_changed_value_waits_as_a_correction_and_is_never_overwritten(w):
    correction = _corrected(w)
    current = services.current_records("lines")[("lines", correction.row_id)]
    assert current.version == 1 and current.values["amount"] == 100000
    assert correction.values["amount"] == 110000
    assert list(services.pending_corrections()) == [correction]
    # The same changed package again: the correction is already waiting.
    changed = h.quarter(Q3)
    changed["lines"][1] = h.line("2026-07", "operating", "expense", "lawn-care", "1100.00")
    record = h.upload(changed, "2026-07", "2026-09", w["board"])
    view = services.preview(record)
    assert view.totals["pending"] == 1 and view.totals["changed"] == 0
    services.commit(record, expect=view.fingerprint(), actor=w["board"])
    assert HistoricCorrection.objects.count() == 1


def test_accepting_a_correction_keeps_the_earlier_version(w):
    correction = _corrected(w)
    with pytest.raises(services.HistoricError):
        services.decide(correction, accept=True, reason="", actor=w["board2"])
    services.decide(correction, accept=True, reason="Report reissued", actor=w["board2"])
    versions = list(HistoricRecord.objects.filter(row_id=correction.row_id).order_by("version"))
    assert [v.version for v in versions] == [1, 2]
    assert versions[0].values["amount"] == 100000 and versions[1].values["amount"] == 110000
    assert versions[1].correction_id == correction.pk
    assert correction.decision.reason == "Report reissued"
    assert services.current_records()[("lines", correction.row_id)].values["amount"] == 110000
    with pytest.raises(services.HistoricError):
        services.decide(correction, accept=False, reason="", actor=w["board"])
    event = AuditEvent.objects.filter(action="historic.correction_accepted").get()
    assert event.metadata == {"correction_id": correction.pk, "file": "lines", "version": 2}


def test_rejecting_a_correction_keeps_the_figure(w):
    correction = _corrected(w)
    services.decide(correction, accept=False, reason="", actor=w["board"])
    assert services.current_records()[("lines", correction.row_id)].values["amount"] == 100000
    assert HistoricRecord.objects.filter(row_id=correction.row_id).count() == 1
    assert not services.pending_corrections().exists()


def test_corrections_are_decided_by_the_board_only(w):
    correction = _corrected(w)
    for who in ("manager", "auditor", "owner"):
        with pytest.raises(PermissionDenied):
            services.decide(correction, accept=False, reason="", actor=w[who])


def test_a_stale_correction_cannot_be_accepted(w):
    correction = _corrected(w)
    again = h.quarter(Q3)
    again["lines"][1] = h.line("2026-07", "operating", "expense", "lawn-care", "1200.00")
    record = h.upload(again, "2026-07", "2026-09", w["board"])
    services.commit(record, expect=services.preview(record).fingerprint(), actor=w["board"])
    newer = HistoricCorrection.objects.exclude(pk=correction.pk).get()
    services.decide(newer, accept=True, reason="Final report", actor=w["board"])
    with pytest.raises(services.HistoricError):
        services.decide(correction, accept=True, reason="Earlier report", actor=w["board"])


def test_my_items_shows_corrections_to_the_board(w):
    from core.my_items import items_for

    _corrected(w)
    titles = [i.title for i in items_for(w["board"])]
    assert any("Historic data: 1 correction" in t for t in titles)
    assert not any("Historic data" in i.title for i in items_for(w["manager"]))


# --- The manifest ------------------------------------------------------------------------------


def _zip(members: dict[str, bytes]) -> SimpleUploadedFile:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    return SimpleUploadedFile("historic.zip", out.getvalue(), content_type="application/zip")


def _members(tables, start="2026-07", end="2026-09"):
    data = services.build_zip(tables, start=start, end=end)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {n: archive.read(n) for n in archive.namelist()}


def _refused(w, members):
    with h.clean_scan(), pytest.raises(services.HistoricError):
        services.upload(_zip(members), actor=w["board"])


@pytest.mark.parametrize(
    "tamper",
    ["sha", "rows", "format", "version", "extra_file", "missing_file", "no_manifest", "folder"],
)
def test_a_tampered_package_is_refused_and_not_stored(w, tamper):
    members = _members(h.quarter(Q3))
    manifest = json.loads(members["manifest.json"])
    if tamper == "sha":
        members["lines.csv"] = members["lines.csv"].replace(b"1000.00", b"1001.00", 1)
    elif tamper == "rows":
        manifest["files"]["lines.csv"]["rows"] += 1
    elif tamper == "format":
        manifest["format"] = "something-else"
    elif tamper == "version":
        manifest["version"] = 3
    elif tamper == "extra_file":
        members["owners.csv"] = b"name\nSomeone\n"
    elif tamper == "missing_file":
        del members["balances.csv"]
    elif tamper == "no_manifest":
        del members["manifest.json"]
    elif tamper == "folder":
        members["sub/lines.csv"] = members.pop("lines.csv")
    if "manifest.json" in members:
        members["manifest.json"] = json.dumps(manifest).encode()
    _refused(w, members)
    assert not HistoricUpload.objects.exists()
    assert AuditEvent.objects.filter(action="historic.upload_refused").exists()


def test_a_manifest_sha_that_matches_is_accepted(w):
    members = _members(h.quarter(Q3))
    manifest = json.loads(members["manifest.json"])
    assert (
        manifest["files"]["lines.csv"]["sha256"] == hashlib.sha256(members["lines.csv"]).hexdigest()
    )
    with h.clean_scan():
        record = services.upload(_zip(members), actor=w["board"])
    assert record.period_start == "2026-07" and record.sha256
    event = AuditEvent.objects.get(action="historic.uploaded")
    assert set(event.metadata) <= {
        "upload_id",
        "kind",
        "scan",
        "size",
        "period_start",
        "period_end",
        "rows",
    }


def test_an_infected_file_is_refused(w):
    from unittest import mock

    infected = mock.patch("ledger.historic.services.scan", return_value=("infected", "test"))
    with infected, pytest.raises(services.HistoricError):
        services.upload(h.zip_file(h.quarter(Q3), "2026-07", "2026-09"), actor=w["board"])
    assert not HistoricUpload.objects.exists()


def test_a_file_that_is_not_a_package_is_refused(w):
    with h.clean_scan(), pytest.raises(services.HistoricError):
        services.upload(
            SimpleUploadedFile("historic.zip", b"not a zip at all", content_type="application/zip"),
            actor=w["board"],
        )


# --- Row checks and personal data ---------------------------------------------------------------


def _problems(tables, start="2026-07", end="2026-09"):
    parsed = pk.read(services.build_zip(tables, start=start, end=end), "zip")
    return [str(p) for p in parsed.problems]


def test_values_that_look_like_personal_data_are_refused(w):
    for description in (
        "Paid back to someone@example.com",
        "Call 610-555-0142 about it",
        "Account 12345678",
        "acct 1234567",
        "Routing: 021000021",
        "Transfer 123456789012",
        "Call (215) 555-0100",
        "Call 215-555-0100",
        "Call +1 215 555 0100",
        "Call 2155550100",
    ):
        tables = h.quarter(Q3)
        tables["lines"][0] = h.line(
            "2026-07", "operating", "income", "assessments", "6600.00", description=description
        )
        problems = _problems(tables)
        assert any("personal data" in p for p in problems), description
        # The problem never repeats the value.
        assert not any(description in p for p in problems)


def test_invoice_and_check_numbers_of_seven_to_nine_digits_pass():
    for description in ("Lawn care inv 10423377", "Check 1234567", "Invoice 987654321"):
        tables = h.quarter(Q3)
        tables["lines"][0] = h.line(
            "2026-07", "operating", "income", "assessments", "6600.00", description=description
        )
        assert not any("personal data" in p for p in _problems(tables)), description


def test_columns_the_format_does_not_define_are_refused():
    data = services.build_zip(h.quarter(Q3), start="2026-07", end="2026-09")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = {n: archive.read(n) for n in archive.namelist()}
    members["lines.csv"] = members["lines.csv"].replace(b"source_ref", b"source_ref,owner_name", 1)
    manifest = json.loads(members["manifest.json"])
    manifest["files"]["lines.csv"]["sha256"] = hashlib.sha256(members["lines.csv"]).hexdigest()
    members["manifest.json"] = json.dumps(manifest).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for n, b in members.items():
            archive.writestr(n, b)
    parsed = pk.read(out.getvalue(), "zip")
    assert any("owner_name" in str(p) for p in parsed.problems)
    assert "lines" not in parsed.rows


@pytest.mark.parametrize(
    "amount,ok",
    [("1000.00", True), ("1000", False), ("1,000.00", False), ("-5.00", False), ("10.5", False)],
)
def test_amounts_follow_the_format(amount, ok):
    # A transfer's amount is always positive (an income or expense line may
    # be negative, D139: test_historic_v2.py).
    tables = {
        "lines": [
            h.line("2026-07", "operating", "transfer_out", "reserve-transfer", amount, ref="T1"),
            h.line("2026-07", "reserve", "transfer_in", "reserve-transfer", "1000.00", ref="T1"),
        ]
    }
    assert (not _problems(tables)) is ok


def test_a_bank_balance_may_be_below_zero_and_is_flagged():
    tables = {
        "lines": [h.line("2026-07", "reserve", "expense", "pond", "500.00")],
        "balances": [h.balance("2026-07", "reserve", "-250.00")],
    }
    parsed = pk.read(services.build_zip(tables, start="2026-07", end="2026-07"), "zip")
    assert parsed.ok
    checks, _table = pk.checks(parsed)
    negative = next(c for c in checks if c["key"] == "negative")
    assert not negative["ok"] and negative["items"] == [("2026-07", "reserve", -25000)]


def test_months_outside_the_period_and_duplicate_row_ids_are_problems():
    tables = {
        "lines": [
            h.line("2026-07", "operating", "expense", "lawn-care", "10.00"),
            h.line("2026-07", "operating", "expense", "lawn-care", "10.00"),
            h.line("2026-12", "operating", "expense", "lawn-care", "10.00", n=2),
        ]
    }
    problems = _problems(tables)
    assert any("twice" in p for p in problems)
    assert any("outside the manifest's period" in p for p in problems)


def test_the_template_example_rows_are_refused_until_deleted():
    parsed = pk.read(services.template_zip(), "zip")
    assert parsed.problems and all("example row" in p.message for p in parsed.problems)
    workbook = pk.read(services.template_xlsx(), "xlsx")
    assert workbook.problems and all("example row" in p.message for p in workbook.problems)


def test_a_workbook_package_reads_like_the_zip(w):
    tables = h.quarter(Q3)
    data = services.build_xlsx(tables, start="2026-07", end="2026-09")
    parsed = pk.read(data, "xlsx")
    assert parsed.ok
    from_zip = pk.read(services.build_zip(tables, start="2026-07", end="2026-09"), "zip")
    assert [r.values for r in parsed.all_rows()] == [r.values for r in from_zip.all_rows()]
    with h.clean_scan():
        record = services.upload(
            SimpleUploadedFile("historic.xlsx", data, content_type=services.XLSX_TYPE),
            actor=w["board"],
        )
    assert record.kind == "xlsx"


# --- The spec's checks -------------------------------------------------------------------------


def test_balance_continuity_is_checked_within_one_cent():
    good = pk.read(services.build_zip(h.quarter(Q3), start="2026-07", end="2026-09"), "zip")
    checks, table = pk.checks(good)
    assert next(c for c in checks if c["key"] == "continuity")["ok"]
    aug = table[datetime.date(2026, 8, 1)]["operating"]
    assert aug.expected == aug.closing and aug.difference == 0

    off = h.quarter(Q3)
    # September's operating balance $0.01 off: still fine; $5.00 off: shown.
    off["balances"][4] = h.balance("2026-09", "operating", "25300.01")
    checks, _t = pk.checks(pk.read(services.build_zip(off, start="2026-07", end="2026-09"), "zip"))
    assert next(c for c in checks if c["key"] == "continuity")["ok"]
    off["balances"][4] = h.balance("2026-09", "operating", "25305.00")
    parsed = pk.read(services.build_zip(off, start="2026-07", end="2026-09"), "zip")
    checks, _t = pk.checks(parsed)
    continuity = next(c for c in checks if c["key"] == "continuity")
    assert not continuity["ok"] and continuity["items"] == [("2026-09", "operating", 500)]
    assert parsed.ok  # shown, not refused


def test_missing_months_and_unpaired_transfers_are_flagged():
    tables = h.quarter(("2026-07", "2026-09"))
    tables["lines"] = [
        r for r in tables["lines"] if not (r[3] == "transfer_in" and r[1] == "2026-09")
    ]
    parsed = pk.read(services.build_zip(tables, start="2026-07", end="2026-09"), "zip")
    checks, _t = pk.checks(parsed)
    months = next(c for c in checks if c["key"] == "months")
    assert not months["ok"] and ("2026-08", "lines") in months["items"]
    assert not next(c for c in checks if c["key"] == "transfers")["ok"]


def test_go_live_opening_balances_are_compared_with_the_last_month(w):
    from ledger.models import AccountingSetup

    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2026, 9, 30)
    setup.opening_cash_cents = 2530000
    setup.save()
    record = h.upload(h.quarter(Q3), "2026-07", "2026-09", w["board"])
    view = services.preview(record)
    rows = {r["fund"]: r for r in view.go_live["rows"]}
    # quarter(): operating ends at $25,300.00, reserve at $21,500.00.
    assert rows["operating"]["historic"] == 2530000 and rows["operating"]["difference"] == 0
    assert rows["reserve"]["historic"] == 2150000 and rows["reserve"]["difference"] == 2150000
    assert view.go_live["ok"] is False and not view.go_live["notes"]


# --- The mapping ----------------------------------------------------------------------------


def test_the_category_mapping_is_remembered(w):
    record = h.upload(h.quarter(Q3), "2026-07", "2026-09", w["board"])
    view = services.preview(record)
    assert {c["code"] for c in view.unmapped} == {"assessments", "lawn-care"}
    assert not view.can_commit
    with pytest.raises(services.HistoricError):
        services.commit(record, expect=view.fingerprint(), actor=w["board"])
    lawn = next(c for c in view.categories if c["code"] == "lawn-care")
    assert lawn["suggested"] == "5100 Lawn care"
    h.map_all(record, w["board"])
    later = h.upload(h.quarter(("2026-10",)), "2026-10", "2026-10", w["board"])
    assert services.preview(later).unmapped == []
    # A changed mapping is a new row; the newest wins.
    services.save_mapping(
        side="expense", code="lawn-care", account="5300 Insurance", actor=w["board"]
    )
    assert services.mapping()[("expense", "lawn-care")] == "5300 Insurance"
    assert HistoricCategoryMap.objects.filter(category_code="lawn-care").count() == 2
    with pytest.raises(services.HistoricError):
        services.save_mapping(side="expense", code="lawn-care", account="Made up", actor=w["board"])


def test_a_mapping_change_after_the_preview_stops_the_import(w):
    record = h.upload(h.quarter(Q3), "2026-07", "2026-09", w["board"])
    h.map_all(record, w["board"])
    expect = services.preview(record).fingerprint()
    services.save_mapping(
        side="expense", code="lawn-care", account="5300 Insurance", actor=w["board"]
    )
    with pytest.raises(services.HistoricError):
        services.commit(record, expect=expect, actor=w["board"])
    assert not HistoricBatch.objects.exists()


# --- Authorization -----------------------------------------------------------------------------


def test_the_manager_uploads_and_previews_but_never_imports_or_maps(w):
    record = h.upload(h.quarter(Q3), "2026-07", "2026-09", w["manager"])
    view = services.preview(record)
    with pytest.raises(PermissionDenied):
        services.commit(record, expect=view.fingerprint(), actor=w["manager"])
    with pytest.raises(PermissionDenied):
        services.save_mapping(
            side="expense", code="lawn-care", account="5100 Lawn care", actor=w["manager"]
        )


def test_auditor_and_owner_cannot_upload(w):
    for who in ("auditor", "owner"):
        with pytest.raises(PermissionDenied):
            h.upload(h.quarter(Q3), "2026-07", "2026-09", w[who])


def test_pages_by_role(client, w):
    record = h.upload(h.quarter(Q3), "2026-07", "2026-09", w["board"])
    pages = [
        reverse("historic_import"),
        reverse("historic_howto"),
        reverse("historic_upload", args=[record.pk]),
        reverse("historic_template", args=["zip"]),
        reverse("historic_template", args=["xlsx"]),
    ]
    for who, code in (("board", 200), ("manager", 200), ("auditor", 200), ("owner", 403)):
        client.force_login(w[who])
        for url in pages:
            assert client.get(url).status_code == code, (who, url)
    client.force_login(w["owner"])
    assert client.get(reverse("historic_upload_file", args=[record.pk])).status_code == 403
    client.force_login(w["auditor"])
    response = client.get(reverse("historic_upload_file", args=[record.pk]))
    assert response.status_code == 200 and response["Cache-Control"] == "private, no-store"


def test_upload_preview_and_import_through_the_pages(client, w):
    client.force_login(w["board"])
    with h.clean_scan():
        response = client.post(
            reverse("historic_import"),
            {"file": h.zip_file(h.quarter(Q3), "2026-07", "2026-09")},
        )
    record = HistoricUpload.objects.get()
    assert response.status_code == 302
    page = client.get(reverse("historic_upload", args=[record.pk])).content.decode()
    assert "Unaudited, from management company reports" in page
    assert "Not saved yet" in page
    form = {"do": "map", "map__income__assessments": "4000 Assessment income"}
    form["map__expense__lawn-care"] = "5100 Lawn care"
    client.post(reverse("historic_upload_action", args=[record.pk]), form)
    fingerprint = services.preview(record).fingerprint()
    client.post(
        reverse("historic_upload_action", args=[record.pk]),
        {"do": "commit", "expect": fingerprint},
    )
    assert HistoricBatch.objects.filter(upload=record, committed_by=w["board"]).exists()
    assert _rows() == 18
    # The manager's import is refused even with the right fingerprint.
    client.force_login(w["manager"])
    response = client.post(
        reverse("historic_upload_action", args=[record.pk]), {"do": "commit", "expect": "x"}
    )
    assert response.status_code == 403


def test_the_feature_switched_off_hides_the_pages(client, w):
    from core.models import FeatureSetting

    FeatureSetting.objects.create(key="historic_import", enabled=False)
    client.force_login(w["board"])
    assert client.get(reverse("historic_import")).status_code == 404


# --- Append-only and audit ---------------------------------------------------------------------


def test_historic_records_are_append_only(w):
    h.import_package(h.quarter(Q3), "2026-07", "2026-09", w["board"])
    record = HistoricRecord.objects.first()
    record.values = {"amount": 1}
    with pytest.raises(AppendOnlyError):
        record.save()
    with pytest.raises(AppendOnlyError):
        record.delete()
    with pytest.raises(AppendOnlyError):
        HistoricRecord.objects.all().delete()
    with pytest.raises(AppendOnlyError):
        HistoricUpload.objects.update(period_start="2020-01")
    with pytest.raises(AppendOnlyError):
        HistoricBatch.objects.first().delete()


def test_the_database_refuses_changes_to_historic_records(w, app_role_connection):
    import psycopg

    h.import_package(h.quarter(Q3), "2026-07", "2026-09", w["board"])
    with pytest.raises(psycopg.Error):
        app_role_connection.execute("UPDATE ledger_historicrecord SET version = 9")
    with pytest.raises(psycopg.Error):
        app_role_connection.execute("DELETE FROM ledger_historicbatch")


def test_the_import_is_audited_with_counts_only(w):
    batch = h.import_package(h.quarter(Q3), "2026-07", "2026-09", w["board"])
    event = AuditEvent.objects.get(action="historic.imported")
    assert event.metadata["new"] == 18 and event.metadata["batch_id"] == batch.pk
    for value in event.metadata.values():
        assert "Management company" not in str(value)
    mapped = AuditEvent.objects.filter(action="historic.mapped")
    assert mapped.count() == 2 and all(set(e.metadata) == {"side", "changed"} for e in mapped)


def test_system_imports_for_the_demo(w):
    batch = h.import_package(h.quarter(Q3), "2026-07", "2026-09", SYSTEM)
    assert batch.committed_by is None and _rows() == 18


def _moved_to_august(w):
    first = _corrected(w)
    return HistoricCorrection.objects.create(
        batch=first.batch,
        file=first.file,
        row_id=first.row_id,
        current=first.current,
        values={**first.values, "month": "2026-08"},
    )


def test_a_correction_that_moves_a_figure_is_stored_in_its_new_month(w):
    correction = _moved_to_august(w)
    services.decide(correction, accept=True, reason="Posted a month late", actor=w["board2"])
    record = services.current_records()[("lines", correction.row_id)]
    assert record.month == datetime.date(2026, 8, 1) and record.values["month"] == "2026-08"


@pytest.mark.parametrize("closed", ["2026-07", "2026-08"])
def test_a_correction_changes_neither_a_closed_month_it_leaves_nor_one_it_joins(w, closed):
    from core.policy import SYSTEM
    from ledger.books import periods

    correction = _moved_to_august(w)
    periods.close_period(
        kind=periods.PeriodKind.MONTH, key=closed, summary={}, how="manual", actor=SYSTEM
    )
    with pytest.raises(services.HistoricError, match="closed periods"):
        services.decide(correction, accept=True, reason="Report p.3", actor=w["board2"])
