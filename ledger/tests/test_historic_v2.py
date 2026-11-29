"""Historic import format v2 (D139): the manifest's basis (v1 still accepted,
"not stated"), reconciling.csv (signed amounts only there, the same re-import
rules and personal-data refusals), the bank-against-books check per fund and
month, the board's append-only notes on unexplained differences (one by one,
or all under $1 as rounding), the basis every imported month carries, and the
import summary. Fictional data only."""

from __future__ import annotations

import datetime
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
from ledger.historic import package as pk
from ledger.historic import services
from ledger.historic.models import (
    HistoricBatch,
    HistoricCorrection,
    HistoricDifferenceNote,
    HistoricMonthBasis,
    HistoricRecord,
    HistoricUpload,
)
from ledger.tests import historic_helpers as h

pytestmark = pytest.mark.django_db

Q3 = ("2026-07", "2026-08", "2026-09")
JUL, AUG, SEP = (datetime.date(2026, m, 1) for m in (7, 8, 9))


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


def _parse(tables, start="2026-07", end="2026-09", **kw) -> pk.Package:
    return pk.read(services.build_zip(tables, start=start, end=end, **kw), "zip")


def _problems(tables, **kw) -> list[str]:
    return [str(p) for p in _parse(tables, **kw).problems]


def _shifted(tables, month, fund, delta_cents):
    """The quarter with one month end's bank balance moved by ``delta_cents``
    (the months after keep their own balances)."""
    out = {k: [list(r) for r in v] for k, v in tables.items()}
    for row in out["balances"]:
        if row[1] == month and row[2] == fund:
            row[4] = pk.cents_text(pk.parse_cents(row[4], signed=True) + delta_cents)
    return out


def _upload(tables, actor, start="2026-07", end="2026-09", **kw):
    data = services.build_zip(tables, start=start, end=end, **kw)
    with h.clean_scan():
        return services.upload(
            SimpleUploadedFile("historic.zip", data, content_type="application/zip"), actor=actor
        )


def _import(tables, actor, **kw):
    record = _upload(tables, actor, **kw)
    h.map_all(record, actor)
    view = services.preview(record)
    return record, services.commit(record, expect=view.fingerprint(), actor=actor)


def _zip(members: dict[str, bytes]) -> SimpleUploadedFile:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    return SimpleUploadedFile("historic.zip", out.getvalue(), content_type="application/zip")


def _members(tables, **kw):
    data = services.build_zip(tables, start="2026-07", end="2026-09", **kw)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {n: archive.read(n) for n in archive.namelist()}


# --- Versions and the basis --------------------------------------------------------------------


@pytest.mark.parametrize("basis", ["accrual", "modified_cash"])
def test_a_version_2_package_with_its_basis_is_accepted(w, basis):
    tables = h.quarter(Q3)
    tables["reconciling"] = [h.recon("2026-08", "operating", "interfund", "0.00")]
    record = _upload(tables, w["board"], basis=basis)
    assert record.manifest["version"] == 2 and record.manifest["basis"] == basis
    view = services.preview(record)
    assert view.package.ok and view.basis == basis
    assert view.outcomes["reconciling"]["new"] == 1


def test_a_version_1_package_is_still_accepted_with_basis_not_stated(w):
    record, batch = _import(h.quarter(Q3), w["board"], version=1)
    assert record.manifest["version"] == 1 and record.manifest["basis"] == "not_stated"
    assert batch.basis == "not_stated" and batch.counts["new"] == 18
    assert set(services.month_bases().values()) == {"not_stated"}
    assert services.preview(record).basis_label == "Basis not stated"


@pytest.mark.parametrize("basis", [None, "", "cash", "ACCRUAL", "accrual basis", 2, True])
def test_a_bad_basis_is_refused_with_a_plain_message(w, basis):
    members = _members(h.quarter(Q3))
    manifest = json.loads(members["manifest.json"])
    if basis is None:
        del manifest["basis"]
    else:
        manifest["basis"] = basis
    members["manifest.json"] = json.dumps(manifest).encode()
    with h.clean_scan(), pytest.raises(services.HistoricError) as exc:
        services.upload(_zip(members), actor=w["board"])
    message = str(exc.value)
    assert "basis" in message and '"accrual" or "modified_cash"' in message
    assert not HistoricUpload.objects.exists()
    event = AuditEvent.objects.get(action="historic.upload_refused")
    assert event.metadata == {"reason": "manifest", "kind": "zip"}


@pytest.mark.parametrize("version", [0, 3, "2.0", "two"])
def test_other_versions_are_refused(version):
    data = services.build_zip(h.quarter(Q3), start="2026-07", end="2026-09")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = {n: archive.read(n) for n in archive.namelist()}
    manifest = json.loads(members["manifest.json"])
    manifest["version"] = version
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        for n, b in members.items():
            if n != "manifest.json":
                archive.writestr(n, b)
    with pytest.raises(pk.PackageError, match="reads versions 1 and 2"):
        pk.read(out.getvalue(), "zip")


def test_reconciling_csv_in_a_version_1_package_is_refused():
    tables = h.quarter(Q3)
    tables["reconciling"] = [h.recon("2026-08", "operating", "other", "1.00")]
    with pytest.raises(pk.PackageError, match="format version 2"):
        _parse(tables, version=1)


def test_a_workbook_carries_the_basis_and_the_reconciling_sheet():
    tables = h.quarter(Q3)
    tables["reconciling"] = [
        h.recon("2026-08", "operating", "receivables", "-125.50"),
        h.recon("2026-08", "reserve", "interfund", "40.00"),
    ]
    data = services.build_xlsx(tables, start="2026-07", end="2026-09", basis="modified_cash")
    parsed = pk.read(data, "xlsx")
    assert parsed.ok and parsed.manifest["basis"] == "modified_cash"
    assert [r.values["amount"] for r in parsed.rows["reconciling"]] == [-12550, 4000]
    assert pk.read(services.build_xlsx(tables, start="2026-07", end="2026-09"), "xlsx").ok


def test_the_template_is_version_2_and_its_reconciling_example_is_refused():
    parsed = pk.read(services.template_zip(), "zip")
    assert parsed.manifest["version"] == 2 and parsed.manifest["basis"] == "accrual"
    assert any(p.file == "reconciling" and "example row" in p.message for p in parsed.problems)


# --- reconciling.csv's values -----------------------------------------------------------------


@pytest.mark.parametrize(
    "amount,ok",
    [
        ("12.50", True),
        ("-12.50", True),
        ("0.00", True),
        ("-0.01", True),
        ("12.5", False),
        ("-1,000.00", False),
        ("+5.00", False),
        ("5", False),
        ("1e3", False),
        ("", False),
    ],
)
def test_reconciling_amounts_are_signed_with_two_places(amount, ok):
    tables = h.quarter(Q3)
    tables["reconciling"] = [h.recon("2026-08", "operating", "receivables", amount)]
    assert (not _problems(tables)) is ok, amount


@pytest.mark.parametrize(
    "file,column",
    [("lines", "amount"), ("budgets", "amount"), ("collections", "assessment_amount")],
)
def test_signed_amounts_are_refused_outside_reconciling(file, column):
    tables = h.quarter(Q3)
    if file == "lines":
        # Only transfers: an income or expense line may be negative (D139).
        tables["lines"][2] = h.line(
            "2026-07", "operating", "transfer_out", "reserve-transfer", "-500.00", ref="T2026-07"
        )
    elif file == "budgets":
        tables["budgets"] = [h.budget_row(2026, 7, "operating", "expense", "lawn-care", "-5.00")]
    else:
        tables["collections"] = [h.collection("2026-07", "44", "44", "40", "-150.00", "", "", "")]
    problems = _problems(tables)
    assert any(f"{file}.csv" in p and column in p and "positive" in p for p in problems)


def test_items_are_the_formats_and_interfund_and_other_are_accepted():
    for item in pk.ITEMS:
        tables = h.quarter(Q3)
        tables["reconciling"] = [h.recon("2026-08", "reserve", item, "1.00")]
        assert not _problems(tables), item
    tables = h.quarter(Q3)
    tables["reconciling"] = [
        h.recon("2026-08", "reserve", "due_to_operating", "1.00"),
        h.recon("2026-08", "escrow", "other", "1.00", n=2),
    ]
    problems = _problems(tables)
    assert any("item must be one of" in p for p in problems)
    assert any("fund must be operating or reserve" in p for p in problems)


@pytest.mark.parametrize("column", ["description", "source_ref"])
@pytest.mark.parametrize(
    "text",
    [
        "Refund to someone@example.com",
        "Call 610-555-0142",
        "Call (215) 555-0100",
        "Transfer 123456789012",
        "acct 4321",
        "Account: 98765",
        "a/c 1234",
        "Routing 021000021",
    ],
)
def test_personal_data_is_refused_in_reconciling_rows(column, text):
    tables = h.quarter(Q3)
    kw = {"description": text} if column == "description" else {"ref": text}
    tables["reconciling"] = [h.recon("2026-08", "operating", "other", "5.00", **kw)]
    problems = _problems(tables)
    assert any("reconciling.csv" in p and column in p and "personal data" in p for p in problems), (
        text
    )
    assert not any(text in p for p in problems)


def test_invoice_numbers_pass_in_reconciling_rows():
    tables = h.quarter(Q3)
    tables["reconciling"] = [
        h.recon("2026-08", "operating", "uncleared_checks", "5.00", description="Check 1234567")
    ]
    assert not _problems(tables)


# --- The check: bank against books ------------------------------------------------------------


def _cell(parsed, month, fund):
    _checks, table = pk.checks(parsed)
    return table[month][fund]


def test_reconciling_items_reduce_a_difference_to_within_a_cent():
    # August's operating bank is $300.00 higher than the books (a check not yet
    # cleared, less a receivable); in September the check clears and the
    # receivable is paid. Each row is that month's change (movement).
    tables = _shifted(h.quarter(Q3), "2026-08", "operating", 30000)
    no_items = _parse(tables)
    aug = _cell(no_items, AUG, "operating")
    assert aug.difference == 30000 and aug.unexplained == 30000
    assert _cell(no_items, SEP, "operating").unexplained == -30000
    tables["reconciling"] = [
        h.recon("2026-08", "operating", "uncleared_checks", "350.00"),
        h.recon("2026-08", "operating", "receivables", "-50.01", n=2),
        h.recon("2026-09", "operating", "uncleared_checks", "-350.00"),
        h.recon("2026-09", "operating", "receivables", "50.01", n=2),
    ]
    parsed = _parse(tables)
    aug = _cell(parsed, AUG, "operating")
    assert aug.reconciling == 29999 and aug.items == 2
    assert aug.books_closing == aug.closing - 30000 and aug.unexplained == 1
    assert aug.reconciled
    sep = _cell(parsed, SEP, "operating")
    assert sep.difference == -30000  # before explanations
    # The opening is August's bank balance itself, not less August's items.
    assert sep.opening == aug.closing and sep.books_closing == aug.closing + sep.flows
    assert sep.reconciling == -29999 and sep.unexplained == -1 and sep.reconciled
    checks, _t = pk.checks(parsed)
    continuity = next(c for c in checks if c["key"] == "continuity")
    assert continuity["ok"] and "2 months differed before" in continuity["detail"]


def test_reconciling_amounts_are_the_months_change_not_the_position():
    """Two months, July and August. July's bank is $300.00 above what its own
    money in and out explains, and July has a $300.00 uncleared-check row;
    August's bank follows from July's bank and August's money in and out,
    with no reconciling row. Read as changes (the rule, D139), August is
    reconciled. Read as month-end positions, July's $300.00 outstanding would
    have to be repeated in August, and August would show $300.00 unexplained
    (its opening would be July's bank less July's items). This test keeps the
    rule from flipping back silently."""
    months = ("2026-06", "2026-07", "2026-08")
    tables = _shifted(h.quarter(months), "2026-07", "operating", 30000)
    for row in tables["balances"]:  # August follows from July's (shifted) bank
        if row[1] == "2026-08" and row[2] == "operating":
            row[4] = pk.cents_text(pk.parse_cents(row[4]) + 30000)
    tables["reconciling"] = [h.recon("2026-07", "operating", "uncleared_checks", "300.00")]
    parsed = _parse(tables, start="2026-06", end="2026-08")
    _checks, table = pk.checks(parsed)
    jul, aug = table[JUL]["operating"], table[AUG]["operating"]
    assert jul.difference == 30000 and jul.unexplained == 0 and jul.reconciled
    assert aug.opening == jul.closing  # the previous month's bank balance
    assert aug.difference == 0 and aug.reconciling == 0
    assert aug.unexplained == 0 and aug.reconciled
    # The position reading would have given $300.00 unexplained in August.
    position_reading = aug.closing - (jul.closing - jul.reconciling + aug.flows) - 0
    assert position_reading == 30000 != aug.unexplained
    # An exporter repeating July's position in August now shows a difference.
    tables["reconciling"].append(h.recon("2026-08", "operating", "uncleared_checks", "300.00"))
    _c, table = pk.checks(_parse(tables, start="2026-06", end="2026-08"))
    assert table[AUG]["operating"].unexplained == -30000


def test_an_unexplained_difference_is_shown_never_refused_or_plugged(w):
    tables = _shifted(h.quarter(Q3), "2026-09", "reserve", 500)
    record, batch = _import(tables, w["board"])
    view = services.preview(record)
    assert view.package.ok
    (row,) = [d for d in view.differences if d["status"] != "reconciled"]
    assert row["key"] == "2026-09:reserve" and row["unexplained"] == 500
    assert row["label"] == "accrual against bank: $5.00 unexplained"
    # Nothing was added to make it balance: only the package's own rows.
    assert HistoricRecord.objects.count() == 18
    assert batch.counts["differences"] == {"before": 1, "after": 1, "noted": 0}


def test_modified_cash_and_version_1_differences_are_labelled_by_basis(w):
    tables = _shifted(h.quarter(Q3), "2026-09", "reserve", 500)
    cash = services.preview(_upload(tables, w["board"], basis="modified_cash"))
    assert [d["label"] for d in cash.differences if d["status"] != "reconciled"] == [
        "modified cash against bank: $5.00 unexplained"
    ]
    v1 = services.preview(_upload(tables, w["board"], version=1))
    assert [d["status"] for d in v1.differences if d["differs_before"]] == ["unexplained"]
    assert v1.differences[-1]["label"].startswith("books against bank (basis not stated)")


def test_version_1_shows_every_difference_as_unexplained(w):
    # The same shift a v2 package would explain: v1 has no reconciling items.
    tables = _shifted(h.quarter(Q3), "2026-08", "operating", 30000)
    view = services.preview(_upload(tables, w["board"], version=1))
    assert view.difference_summary["before"] == 2 and view.difference_summary["after"] == 2


# --- Re-imports of reconciling rows -------------------------------------------------------------


def _with_items():
    tables = _shifted(h.quarter(Q3), "2026-08", "operating", 30000)
    tables["reconciling"] = [
        h.recon("2026-08", "operating", "uncleared_checks", "350.00"),
        h.recon("2026-08", "operating", "receivables", "-50.00", n=2),
    ]
    return tables


def test_reconciling_rows_reimport_idempotently(w):
    _import(_with_items(), w["board"])
    assert HistoricRecord.objects.filter(file="reconciling").count() == 2
    again = _upload(_with_items(), w["board"])
    view = services.preview(again)
    assert view.outcomes["reconciling"] == {
        "new": 0,
        "skipped": 2,
        "changed": 0,
        "pending": 0,
        "not_in_export": 0,
    }
    services.commit(again, expect=view.fingerprint(), actor=w["board"])
    assert HistoricRecord.objects.filter(file="reconciling").count() == 2
    assert not HistoricCorrection.objects.exists()


def test_a_corrected_reconciling_row_is_offered_not_overwritten(w):
    _import(_with_items(), w["board"])
    changed = _with_items()
    changed["reconciling"][1] = h.recon("2026-08", "operating", "receivables", "-49.00", n=2)
    record = _upload(changed, w["board"])
    view = services.preview(record)
    assert view.outcomes["reconciling"]["changed"] == 1
    services.commit(record, expect=view.fingerprint(), actor=w["board"])
    correction = HistoricCorrection.objects.get()
    assert correction.file == "reconciling" and correction.values["amount"] == -4900
    current = services.current_records("reconciling")[("reconciling", correction.row_id)]
    assert current.version == 1 and current.values["amount"] == -5000
    with pytest.raises(PermissionDenied):
        services.decide(correction, accept=True, reason="Reissued", actor=w["manager"])
    services.decide(correction, accept=True, reason="Report reissued", actor=w["board2"])
    versions = HistoricRecord.objects.filter(row_id=correction.row_id).order_by("version")
    assert [v.values["amount"] for v in versions] == [-5000, -4900]


def test_a_reconciling_row_missing_later_is_listed_not_deleted(w):
    _import(_with_items(), w["board"])
    fewer = _with_items()
    fewer["reconciling"] = fewer["reconciling"][:1]
    view = services.preview(_upload(fewer, w["board"]))
    assert view.outcomes["reconciling"]["not_in_export"] == 1
    assert HistoricRecord.objects.filter(file="reconciling").count() == 2


# --- Noting a difference ----------------------------------------------------------------------


def _four_differences():
    """June to September: July operating $0.40 off, August reserve $0.99 off,
    September operating $5.00 off (the later months carry the shift on)."""
    tables = h.quarter(("2026-06", *Q3))
    for month, fund, delta in (
        ("2026-07", "operating", 40),
        ("2026-08", "reserve", 99),
        ("2026-09", "operating", 500),
    ):
        for row in tables["balances"]:
            later = row[1] >= month
            if later and row[2] == fund:
                row[4] = pk.cents_text(pk.parse_cents(row[4]) + delta)
    return tables


def _review(w, tables=None):
    record, _batch = _import(tables or _four_differences(), w["board"], start="2026-06")
    return record


def test_a_board_member_notes_unexplained_months_one_record_each(w):
    record = _review(w)
    view = services.preview(record)
    assert [d["key"] for d in view.can_note] == [
        "2026-07:operating",
        "2026-08:reserve",
        "2026-09:operating",
    ]
    before = [(d["key"], d["unexplained"]) for d in view.differences]
    rows_before = HistoricRecord.objects.count()
    reason = "rounding: the reserve page reports interest in whole dollars"
    made = services.note_differences(
        record, ["2026-07:operating", "2026-08:reserve"], reason=reason, actor=w["board2"]
    )
    assert len(made) == 2
    for note in made:
        assert note.noted_by == w["board2"] and note.reason == reason and note.noted_at
        assert note.basis == "accrual" and not note.rounding
    assert {(n.month, n.fund, n.difference_cents) for n in made} == {
        (JUL, "operating", 40),
        (AUG, "reserve", 99),
    }
    view = services.preview(record)
    # A note changes no figure.
    assert [(d["key"], d["unexplained"]) for d in view.differences] == before
    assert HistoricRecord.objects.count() == rows_before
    statuses = {d["key"]: d["status"] for d in view.differences if d["status"] != "reconciled"}
    assert statuses == {
        "2026-07:operating": "noted",
        "2026-08:reserve": "noted",
        "2026-09:operating": "unexplained",
    }
    assert view.difference_summary["text"] == (
        "3 months differ before explanations, 3 after, 2 noted"
    )
    event = AuditEvent.objects.get(action="historic.differences_noted")
    assert event.metadata == {"upload_id": record.pk, "count": 2, "rounding": False}
    assert reason not in json.dumps(event.metadata)


def test_noting_is_the_boards(w):
    record = _review(w)
    for who in ("manager", "auditor", "owner"):
        with pytest.raises(PermissionDenied):
            services.note_differences(
                record, ["2026-09:operating"], reason="Rounding", actor=w[who]
            )
        with pytest.raises(PermissionDenied):
            services.note_rounding(record, actor=w[who])
    assert not HistoricDifferenceNote.objects.exists()


def test_a_note_needs_a_reason_without_personal_data_and_an_open_difference(w):
    record = _review(w)
    for reason in ("", "   ", "Asked treasurer@example.com", "See acct 1234"):
        with pytest.raises(services.HistoricError):
            services.note_differences(
                record, ["2026-09:operating"], reason=reason, actor=w["board"]
            )
    for keys in ([], ["2026-08:operating"], ["2026-12:operating"], ["nonsense"]):
        with pytest.raises(services.HistoricError):
            services.note_differences(record, keys, reason="Rounding", actor=w["board"])
    services.note_differences(record, ["2026-09:operating"], reason="Timing", actor=w["board"])
    with pytest.raises(services.HistoricError):  # noted already
        services.note_differences(record, ["2026-09:operating"], reason="Again", actor=w["board"])
    assert HistoricDifferenceNote.objects.count() == 1


def test_note_all_differences_under_one_dollar_as_rounding(w):
    record = _review(w)
    made = services.note_rounding(record, actor=w["board"])
    assert sorted((n.month, n.fund) for n in made) == [(JUL, "operating"), (AUG, "reserve")]
    assert all(n.rounding and n.reason == services.ROUNDING_REASON for n in made)
    view = services.preview(record)
    assert [d["key"] for d in view.can_note] == ["2026-09:operating"]  # $5.00 stays
    assert view.rounding == []
    event = AuditEvent.objects.get(action="historic.differences_noted")
    assert event.metadata == {"upload_id": record.pk, "count": 2, "rounding": True}
    with pytest.raises(services.HistoricError):
        services.note_rounding(record, actor=w["board"])
    with pytest.raises(services.HistoricError):  # $5.00 is not rounding
        services.note_differences(
            record, ["2026-09:operating"], reason="x", actor=w["board"], rounding=True
        )


def test_a_note_holds_only_for_the_difference_it_was_made_on(w):
    record = _review(w)
    services.note_differences(record, ["2026-09:operating"], reason="Timing", actor=w["board"])
    other = _four_differences()
    for row in other["balances"]:
        if row[1] == "2026-09" and row[2] == "operating":
            row[4] = pk.cents_text(pk.parse_cents(row[4]) + 100)
    view = services.preview(_upload(other, w["board"], start="2026-06"))
    sep = next(d for d in view.differences if d["key"] == "2026-09:operating")
    assert sep["unexplained"] == 600 and sep["status"] == "unexplained" and sep["note"] is None


def test_notes_are_append_only(w, app_role_connection):
    import psycopg

    record = _review(w)
    (note,) = services.note_differences(
        record, ["2026-09:operating"], reason="Timing", actor=w["board"]
    )
    note.reason = "Changed"
    with pytest.raises(AppendOnlyError):
        note.save()
    with pytest.raises(AppendOnlyError):
        note.delete()
    with pytest.raises(AppendOnlyError):
        HistoricDifferenceNote.objects.update(reason="x")
    with pytest.raises(psycopg.Error):
        app_role_connection.execute("UPDATE ledger_historicdifferencenote SET reason = 'x'")
    with pytest.raises(psycopg.Error):
        app_role_connection.execute("DELETE FROM ledger_historicmonthbasis")


def test_noting_through_the_review_page(client, w):
    record = _review(w)
    url = reverse("historic_upload", args=[record.pk])
    action = reverse("historic_upload_action", args=[record.pk])
    client.force_login(w["manager"])
    page = client.get(url).content.decode()
    assert "3 months differ before explanations, 3 after, 0 noted" in page
    assert 'name="do" value="note"' not in page
    assert client.post(action, {"do": "note_rounding"}).status_code == 403
    assert (
        client.post(
            action, {"do": "note", "month": ["2026-09:operating"], "reason": "Timing"}
        ).status_code
        == 403
    )
    client.force_login(w["board"])
    page = client.get(url).content.decode()
    assert "accrual against bank: $5.00 unexplained" in page
    assert "Note all differences under $1 as rounding" in page and "data-confirm=" in page
    client.post(action, {"do": "note_rounding"})
    client.post(
        action,
        {"do": "note", "month": ["2026-09:operating"], "reason": "Timing of a deposit"},
    )
    assert HistoricDifferenceNote.objects.count() == 3
    page = client.get(url).content.decode()
    assert "3 months differ before explanations, 3 after, 3 noted" in page
    assert "Noted: Timing of a deposit" in page
    # Another review that does not exist: 404, nothing noted.
    missing = reverse("historic_upload_action", args=[record.pk + 999])
    assert client.post(missing, {"do": "note_rounding"}).status_code == 404


# --- Every month carries its basis ---------------------------------------------------------------


def test_every_imported_month_carries_its_basis(w):
    _import(h.quarter(Q3), w["board"], version=1)
    assert services.month_bases() == dict.fromkeys((JUL, AUG, SEP), "not_stated")
    # The v2 re-export of the same figures states accrual: every row is
    # skipped, but the months now carry the stated basis.
    _record, batch = _import(h.quarter(Q3), w["board"])
    assert batch.counts["new"] == 0 and batch.basis == "accrual"
    assert services.month_bases() == dict.fromkeys((JUL, AUG, SEP), "accrual")
    # A version 1 package never hides a stated basis.
    _import(h.quarter(Q3), w["board"], version=1)
    assert services.month_bases() == dict.fromkeys((JUL, AUG, SEP), "accrual")
    # A package stating another basis says so before importing.
    record = _upload(h.quarter(Q3), w["board"], basis="modified_cash")
    view = services.preview(record)
    assert any("were imported before on the accrual basis" in n for n in view.notes)
    services.commit(record, expect=view.fingerprint(), actor=w["board"])
    assert services.month_bases() == dict.fromkeys((JUL, AUG, SEP), "modified_cash")
    assert HistoricMonthBasis.objects.count() == 9


def test_the_import_summary_and_its_audit(w):
    _record, batch = _import(_four_differences(), w["board"], start="2026-06")
    assert batch.counts["differences"] == {"before": 3, "after": 3, "noted": 0}
    event = AuditEvent.objects.get(action="historic.imported")
    assert event.metadata["basis"] == "accrual"
    assert (event.metadata["differ_before"], event.metadata["differ_after"]) == (3, 3)
    assert event.metadata["noted"] == 0
    tables = _four_differences()
    tables["reconciling"] = [h.recon("2026-09", "operating", "deposits_in_transit", "5.00")]
    view = services.preview(_upload(tables, w["board"], start="2026-06"))
    assert view.difference_summary["text"] == (
        "3 months differ before explanations, 2 after, 0 noted"
    )
    assert HistoricBatch.objects.count() == 1


# --- Signed income and expense lines (owner decision 2026-11-29) -------------------------------


def _with_credits():
    """The quarter with three fictional credits and reversals: a snow removal
    charge partly backed out, an insurance premium reclassified to prepaid,
    and a negative miscellaneous income line."""
    tables = h.quarter(Q3)
    tables["lines"] += [
        h.line("2026-07", "operating", "expense", "snow-removal", "4100.00"),
        h.line(
            "2026-08",
            "operating",
            "expense",
            "snow-removal",
            "-2050.00",
            description="Snow removal charge partly backed out",
        ),
        h.line(
            "2026-08",
            "operating",
            "expense",
            "insurance",
            "-893.75",
            description="Premium reclassified to prepaid",
        ),
        h.line("2026-09", "operating", "income", "other", "-24.73", description="Misc. income"),
    ]
    return tables


@pytest.mark.parametrize(
    "kind,code,amount",
    [
        ("expense", "snow-removal", "-2050.00"),
        ("expense", "insurance", "-893.75"),
        ("income", "other", "-24.73"),
        ("income", "interest", "-0.01"),
    ],
)
def test_a_negative_income_or_expense_line_is_accepted(kind, code, amount):
    tables = h.quarter(Q3)
    tables["lines"].append(h.line("2026-08", "operating", kind, code, amount))
    parsed = _parse(tables)
    assert parsed.ok, [str(p) for p in parsed.problems]
    row = next(r for r in parsed.rows["lines"] if r.values["category_code"] == code)
    assert row.values["amount"] == pk.parse_cents(amount, signed=True) < 0


@pytest.mark.parametrize("kind", ["transfer_in", "transfer_out"])
def test_a_negative_transfer_is_refused_plainly(kind):
    tables = h.quarter(Q3)
    tables["lines"].append(h.line("2026-08", "reserve", kind, "reserve-transfer", "-500.00", n=2))
    problems = _problems(tables)
    assert any(
        "lines.csv" in p and "amount" in p and "positive decimals with exactly two places" in p
        for p in problems
    ), problems


@pytest.mark.parametrize("kind", ["income", "expense"])
@pytest.mark.parametrize("amount", ["0.00", "-0.00"])
def test_a_zero_income_or_expense_line_is_refused(kind, amount):
    tables = h.quarter(Q3)
    tables["lines"].append(h.line("2026-08", "operating", kind, "other", amount))
    problems = _problems(tables)
    assert any("lines.csv" in p and "never zero" in p for p in problems), problems


@pytest.mark.parametrize(
    "amount", ["-12.5", "-1,000.00", "--5.00", "+5.00", "- 5.00", "-5", "5.00-", "(5.00)", "-1e3"]
)
def test_a_badly_written_signed_line_is_refused(amount):
    tables = h.quarter(Q3)
    tables["lines"].append(h.line("2026-08", "operating", "expense", "insurance", amount))
    problems = _problems(tables)
    assert any(
        "lines.csv" in p and "amount" in p and "a minus sign for a credit or reversal" in p
        for p in problems
    ), (amount, problems)


def test_budgets_and_collections_stay_positive_only():
    tables = h.quarter(Q3)
    tables["budgets"] = [h.budget_row(2026, 8, "operating", "expense", "snow-removal", "-5.00")]
    tables["collections"] = [h.collection("2026-08", "44", "44", "40", "-150.00", "", "", "")]
    problems = _problems(tables)
    assert any("budgets.csv" in p and "positive" in p for p in problems)
    assert any("collections.csv" in p and "positive" in p for p in problems)


def test_personal_data_is_still_refused_on_a_negative_line():
    tables = h.quarter(Q3)
    tables["lines"].append(
        h.line("2026-08", "operating", "expense", "insurance", "-5.00", description="acct 4321")
    )
    problems = _problems(tables)
    assert any("description" in p and "personal data" in p for p in problems)
    assert not any("acct 4321" in p for p in problems)


def test_a_workbook_carries_negative_lines():
    tables = h.quarter(Q3)
    tables["lines"].append(h.line("2026-08", "operating", "expense", "insurance", "-893.75"))
    parsed = pk.read(services.build_xlsx(tables, start="2026-07", end="2026-09"), "xlsx")
    assert parsed.ok, [str(p) for p in parsed.problems]
    assert any(r.values["amount"] == -89375 for r in parsed.rows["lines"])


def test_a_negative_expense_makes_a_month_reconcile():
    # The operating bank ends August $2,050.00 higher than its charges explain:
    # the management company backed out part of a snow removal charge. Coded
    # as a negative expense, the books' closing rises by the same amount.
    tables = _shifted(h.quarter(Q3), "2026-08", "operating", 205000)
    tables = _shifted(tables, "2026-09", "operating", 205000)
    before = _cell(_parse(tables), AUG, "operating")
    assert before.unexplained == 205000 and not before.reconciled
    tables["lines"].append(
        h.line("2026-08", "operating", "expense", "snow-removal", "-2050.00", n=2)
    )
    parsed = _parse(tables)
    aug = _cell(parsed, AUG, "operating")
    assert aug.expense == 100000 - 205000  # lawn care less the reversal
    assert aug.flows == 660000 - (100000 - 205000) - 50000
    assert aug.books_closing == aug.opening + aug.flows == aug.closing
    assert aug.unexplained == 0 and aug.reconciled
    assert _cell(parsed, SEP, "operating").reconciled
    # A negative income line lowers the books' closing the same way.
    tables["lines"].append(h.line("2026-09", "operating", "income", "other", "-24.73"))
    sep = _cell(_parse(tables), SEP, "operating")
    assert sep.income == 660000 - 2473 and sep.unexplained == 2473
    checks, _t = pk.checks(_parse(tables))
    assert not next(c for c in checks if c["key"] == "continuity")["ok"]


def _map_credits(actor):
    """Map the credits' categories to three different chart lines."""
    from operations.models import ExpenseCategory

    ExpenseCategory.objects.get_or_create(code="5200", defaults={"name": "Snow removal"})
    ExpenseCategory.objects.get_or_create(code="5300", defaults={"name": "Insurance"})
    snow, insurance = "5200 Snow removal", "5300 Insurance"
    services.save_mapping(side="expense", code="snow-removal", account=snow, actor=actor)
    services.save_mapping(side="expense", code="insurance", account=insurance, actor=actor)
    income = services.chart_accounts()["income"]
    assessments = services.suggest("income", "assessments", "Assessments", income) or income[0]
    other = next(a for a in income if a != assessments)
    services.save_mapping(side="income", code="other", account=other, actor=actor)
    return snow, insurance, other


def test_category_totals_net_the_signed_rows(w):
    from ledger import insights

    snow, insurance, other = _map_credits(w["board"])
    _import(_with_credits(), w["board"])
    months = insights.historic_months()
    assert months[JUL].expense[snow] == 410000
    assert months[AUG].expense[snow] == -205000
    assert months[AUG].expense[insurance] == -89375
    assert months[SEP].income[other] == -2473
    assert months[AUG].total_expense == 100000 - 205000 - 89375
    assert months[SEP].total_income == 660000 - 2473
    assert months[AUG].expense_fund["operating"] == 100000 - 205000 - 89375
    # The year nets them too, and a category below zero is kept.
    series = [months[m] for m in (JUL, AUG, SEP)]
    year = insights._years(series)[0]
    assert year["spending"] == 3 * 100000 + 410000 - 205000 - 89375
    assert year["income"] == 3 * 660000 - 2473
    plan = {"income": {}, "expense": {}}
    rows = {r["label"]: r for r in insights._category_rows(series, plan, 3, "expense")}
    assert rows[snow]["actual"] == 205000 and rows[snow]["months"][:3] == [410000, -205000, 0]
    assert rows[insurance]["actual"] == -89375  # shown below zero, never hidden
    income = {r["label"]: r for r in insights._category_rows(series, plan, 3, "income")}
    assert income[other]["actual"] == -2473


def test_the_preview_lists_credits_and_reversals(client, w):
    record = _upload(_with_credits(), w["board"])
    view = services.preview(record)
    credits = view.credits
    assert [(c["month"], c["kind"], c["category_code"], c["amount"]) for c in credits] == [
        (AUG, "expense", "insurance", -89375),
        (AUG, "expense", "snow-removal", -205000),
        (SEP, "income", "other", -2473),
    ]
    assert all(c["fund"] == "operating" and c["outcome"] == "new" for c in credits)
    client.force_login(w["board"])
    url = reverse("historic_upload", args=[record.pk])
    page = client.get(url).content.decode()
    assert "Credits and reversals (3)" in page
    for text in (
        "-$2,050.00",
        "-$893.75",
        "-$24.73",
        "Snow removal charge partly backed out",
        "Premium reclassified to prepaid",
        "Management company monthly report 2026-08 p.1",
        "snow-removal",
        "Aug 2026",
    ):
        assert text in page, text
    # After the import the review page still lists them.
    h.map_all(record, w["board"])
    services.commit(record, expect=services.preview(record).fingerprint(), actor=w["board"])
    page = client.get(url).content.decode()
    assert "Credits and reversals (3)" in page and "-$893.75" in page
    # A package without credits shows no such section.
    plain = _upload(h.quarter(("2026-10",)), w["board"], start="2026-10", end="2026-10")
    page = client.get(reverse("historic_upload", args=[plain.pk])).content.decode()
    assert "Credits and reversals" not in page


def test_a_reimport_that_changes_a_rows_sign_is_offered_as_a_correction(w):
    _import(_with_credits(), w["board"])
    flipped = _with_credits()
    snow_id = "lines:2026-08:operating:expense:snow-removal:1"
    for i, row in enumerate(flipped["lines"]):
        if row[0] == snow_id:
            flipped["lines"][i] = h.line(
                "2026-08",
                "operating",
                "expense",
                "snow-removal",
                "2050.00",
                description="Snow removal charge partly backed out",
            )
    # The same package again: every row skipped, the negative ones included.
    again = services.preview(_upload(_with_credits(), w["board"]))
    assert again.outcomes["lines"]["new"] == 0 and again.outcomes["lines"]["changed"] == 0
    record = _upload(flipped, w["board"])
    view = services.preview(record)
    assert view.outcomes["lines"]["changed"] == 1 and view.outcomes["lines"]["new"] == 0
    assert view.row_outcome[("lines", snow_id)] == "changed"
    assert len(view.credits) == 2  # the flipped row is no longer a credit
    services.commit(record, expect=view.fingerprint(), actor=w["board"])
    correction = HistoricCorrection.objects.get()
    assert correction.row_id == snow_id and correction.values["amount"] == 205000
    current = services.current_records("lines")[("lines", snow_id)]
    assert current.values["amount"] == -205000  # not overwritten
    assert ("amount", "-$2,050.00", "$2,050.00") in services.changed_fields(correction)
    services.decide(correction, accept=True, reason="Report reissued", actor=w["board2"])
    versions = HistoricRecord.objects.filter(row_id=snow_id).order_by("version")
    assert [v.values["amount"] for v in versions] == [-205000, 205000]
