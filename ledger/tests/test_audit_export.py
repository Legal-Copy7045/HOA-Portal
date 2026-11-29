"""The financial audit export (D105): requested by the board or the auditor,
built by the worker, signed like the year-end package, every file in the
manifest, owners by address and account only, downloads audited, refused to
the manager and owners, append-only."""

from __future__ import annotations

import csv
import datetime
import io
import zipfile
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from core.append_only import AppendOnlyError
from ledger.books import audit_export, package
from ledger.models import AuditExport, AuditExportResult
from ledger.tests.test_books import fy, w  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
START, END = datetime.date(2025, 11, 1), datetime.date(2026, 10, 31)


def _built(user):
    with mock.patch("ledger.tasks.build_audit_export.defer"):
        export = audit_export.request_export(START, END, actor=user)
    result = audit_export.build(export)
    assert result.ok, result.error
    return export, result


def _zip(result) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(result.file.open("rb").read()))


def _rows(z, name):
    return list(csv.reader(io.StringIO(z.read(name).decode())))


def test_export_has_every_part_and_its_manifest_verifies(fy):  # noqa: F811
    export, result = _built(fy["auditor"])
    assert export.label == "FY2025"
    data = result.file.open("rb").read()
    assert package.verify(data) == []
    z = zipfile.ZipFile(io.BytesIO(data))
    names = set(z.namelist())
    for expected in (
        "summary/audit-export-summary.pdf",
        "summary/financial-statements.pdf",
        "summary/financial-statements.csv",
        "ledger/general-ledger-detail.csv",
        "ledger/trial-balance-by-fund.csv",
        "journal/journal.csv",
        "owners/owner-subledger.csv",
        "owners/aging-by-account.csv",
        "invoices/invoices.csv",
        "approvals/approval-trail.csv",
        "disbursements/disbursements.csv",
        "bank/bank-lines.csv",
        "bank/unexplained-lines.csv",
        "bank/bank-reconciliations.csv",
        "bank/stripe-payouts-and-deposits.csv",
        "reconciliations/month-end-reconciliations.csv",
        "reserve/reserve-fund-activity.csv",
        "adjustments/adjustments-and-reversals.csv",
        "audit/financial-audit-log.csv",
        "documents/index.csv",
        "README.txt",
        "manifest.json",
    ):
        assert expected in names, expected
    assert result.file_count == len(names) - 1


def test_trial_balance_totals_zero_per_fund(fy):  # noqa: F811
    _export, result = _built(fy["board"])
    rows = _rows(_zip(result), "ledger/trial-balance-by-fund.csv")
    totals = [r for r in rows if r[1].startswith("TOTAL")]
    assert totals and all(r[6] == "0.00" for r in totals)


def test_tampering_is_detected(fy):  # noqa: F811
    _export, result = _built(fy["board"])
    src = _zip(result)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as out:
        for name in src.namelist():
            body = src.read(name)
            if name == "ledger/trial-balance-by-fund.csv":
                body += b"x"
            out.writestr(name, body)
    assert any("trial-balance" in p for p in package.verify(buf.getvalue()))
    assert package.verify(result.file.open("rb").read(), key=b"other") == [
        "The manifest's signature does not match."
    ]


def test_owners_appear_by_address_and_account_only(fy):  # noqa: F811
    from core.scoping import system_access

    _export, result = _built(fy["board"])
    z = _zip(result)
    with system_access("t"):
        from community.models import Person

        owner_name = Person.objects.get(user=fy["owner"]).display_name
    for name in z.namelist():
        if name.endswith(".csv"):
            assert owner_name not in z.read(name).decode(), name
    aging = _rows(z, "owners/aging-by-account.csv")
    assert aging[0][:3] == ["Address", "Lot number", "Account"]
    assert any(r[0] == "1 Alpha Way" for r in aging[1:])


def test_request_and_download_are_audited_and_board_or_auditor_only(client, fy):  # noqa: F811
    for who in ("manager", "owner"):
        with pytest.raises(PermissionDenied):
            audit_export.request_export(START, END, actor=fy[who])
    export, _result = _built(fy["board"])
    client.force_login(fy["manager"])
    url = reverse("audit_export_download", args=[export.pk])
    assert client.get(url).status_code == 403
    assert client.get(reverse("audit_exports")).status_code == 403
    client.force_login(fy["owner"])
    assert client.get(url).status_code == 403
    client.force_login(fy["auditor"])
    r = client.get(url)
    assert r.status_code == 200 and b"".join(r.streaming_content)[:2] == b"PK"
    ev = AuditEvent.objects.get(action="books.audit_export_downloaded")
    assert ev.actor_id == fy["auditor"].pk and set(ev.metadata) <= {"files", "size"}
    assert AuditEvent.objects.filter(action="books.audit_export_requested").exists()
    assert AuditEvent.objects.filter(action="books.audit_export_built").exists()


def test_the_page_queues_the_job_for_a_fiscal_year(client, fy, django_capture_on_commit_callbacks):  # noqa: F811
    client.force_login(fy["board"])
    with (
        mock.patch("ledger.tasks.build_audit_export.defer") as defer,
        django_capture_on_commit_callbacks(execute=True),
    ):
        r = client.post(reverse("audit_exports"), {"year": "2025"})
    assert r.status_code == 302
    export = AuditExport.objects.get()
    defer.assert_called_once_with(export_id=export.pk)  # only the id is queued
    page = client.get(reverse("audit_exports")).content.decode()
    assert "Being built" in page
    from ledger.tasks import build_audit_export

    assert build_audit_export(export_id=export.pk) == 1
    assert "Download" in client.get(reverse("audit_exports")).content.decode()


def test_period_is_checked():
    with pytest.raises(audit_export.AuditExportError):
        audit_export.check_period(END, START)
    with pytest.raises(audit_export.AuditExportError):
        audit_export.check_period(START, datetime.date(2100, 1, 1))
    with pytest.raises(audit_export.AuditExportError):
        audit_export.check_period(datetime.date(2019, 1, 1), datetime.date(2025, 1, 1))


def test_records_are_append_only(fy):  # noqa: F811
    export, result = _built(fy["board"])
    with pytest.raises(AppendOnlyError):
        AuditExport.objects.filter(pk=export.pk).update(label="x")
    with pytest.raises(AppendOnlyError):
        result.delete()
    # A second build of one request returns the first result.
    assert audit_export.build(export).pk == result.pk
    assert AuditExportResult.objects.count() == 1


def test_a_failure_is_recorded_without_details(fy, monkeypatch):  # noqa: F811
    with mock.patch("ledger.tasks.build_audit_export.defer"):
        export = audit_export.request_export(START, END, actor=fy["board"])
    monkeypatch.setattr(audit_export, "_gl_files", mock.Mock(side_effect=RuntimeError("boom")))
    result = audit_export.build(export)
    assert not result.ok and result.error == "RuntimeError"
    assert audit_export.status(export) == "failed"


def test_a_second_request_while_the_first_is_queued_is_queued_too(fy):  # noqa: F811
    """BUG-011: one job per request, run one at a time; never a queueing
    lock that refuses the second defer and leaves it "being built"."""
    from django.db import connection

    from ledger.tasks import build_audit_export

    assert build_audit_export.queueing_lock is None
    assert build_audit_export.lock == "audit_export"
    with mock.patch("django.db.transaction.on_commit", side_effect=lambda fn: fn()):
        first = audit_export.request_export(START, END, actor=fy["board"])
        second = audit_export.request_export(START, END, actor=fy["auditor"])
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT args->>'export_id' FROM procrastinate_jobs WHERE task_name LIKE %s "
            "AND status = 'todo' ORDER BY id",
            ["%build_audit_export"],
        )
        queued = [int(r[0]) for r in cursor.fetchall()]
    assert queued[-2:] == [first.pk, second.pk]
    assert audit_export.build(second).ok
