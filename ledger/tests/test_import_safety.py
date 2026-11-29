"""Statement import safety (D123, owner 2026-11-29): "most of them will be $40
a month from the 44 households. It's imperative we don't have them in the
wrong months", and "someone uploads the wrong month statement ... there
needs to be the ability to reverse it out and re-post a different file".

A realistic fixture: 44 households paying $40 every month of 2026 with the
same description. Imported month by month, a month again, an overlapping
two-month file, same-day identical lines, day/month ambiguity, the
wrong-month file then its reversal, closed months, authorization and the
append-only records. Per-month totals are asserted exactly throughout."""

from __future__ import annotations

import datetime
import json
from collections import defaultdict

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection, transaction

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from ledger import accounting as acc
from ledger import services as ledger_services
from ledger.bankfeeds import imports, matching, reversal, services
from ledger.bankfeeds.base import BankFeedError, TransactionInfo
from ledger.bankfeeds.models import BankLineVoid, ImportBatch
from ledger.books import close, coding, funds
from ledger.books.models import Fund, GLCategory, GLEntry, PeriodClose
from ledger.models import AccountingSetup, BankMatch, BankTransaction

pytestmark = pytest.mark.django_db

HOMES = 44
DUES = "40.00"
TEXT = "MOBILE DEPOSIT HOA ASSESSMENT"
MONTH_TOTAL = HOMES * 4000


def _day(home: int) -> int:
    # Several homes pay on the same day: same date, amount and text.
    return 1 + home % 9


def _month_rows(year: int, month: int) -> list[str]:
    return [
        f"{datetime.date(year, month, _day(h)).isoformat()},{TEXT},{DUES}" for h in range(HOMES)
    ]


def _csv(*months: tuple[int, int], extra: list[str] | None = None) -> bytes:
    rows = ["Date,Description,Amount"]
    for y, m in months:
        rows += _month_rows(y, m)
    rows += extra or []
    return ("\n".join(rows) + "\n").encode()


@pytest.fixture
def w():
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    funds.ensure_default_categories()
    board = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2025, 12, 31)
    setup.save()
    conn = services.add_file_account(display_name="Operating", actor=board)
    funds.save_account(
        conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    return {
        "board": board,
        "board2": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory()]),
        "conn": conn,
    }


def _totals(conn) -> dict:
    out: dict = defaultdict(lambda: [0, 0])
    for day, cents in (
        services.live_lines().filter(connection=conn).values_list("posted_on", "amount_cents")
    ):
        out[(day.year, day.month)][0] += 1
        out[(day.year, day.month)][1] += cents
    return {k: tuple(v) for k, v in out.items()}


def _import(w, data, *, start=None, end=None, confirm=False, actor="manager", name="s.csv"):
    imp = imports.start(
        w["conn"],
        SimpleUploadedFile(name, data),
        actor=w[actor],
        chosen_start=start,
        chosen_end=end,
    )
    if imp.status == "mapping":
        imp = imports.set_mapping(imp, {"date": 0, "description": 1, "amount": 2}, actor=w[actor])
    imp.refresh_from_db()
    return imp


def _commit(w, imp, *, confirm=False, actor="manager"):
    return imports.commit(imp, actor=w[actor], confirm_warnings=confirm)


def _month(m):
    first = datetime.date(2026, m, 1)
    last = (first + datetime.timedelta(days=32)).replace(day=1) - datetime.timedelta(days=1)
    return first, last


# --- Month by month -------------------------------------------------------------------------


def test_twelve_months_of_identical_dues_land_in_their_own_months(w):
    for m in range(1, 13):
        imp = _import(w, _csv((2026, m)), start=_month(m)[0], end=_month(m)[1])
        # Same amount and text as last month, other dates: never a duplicate.
        assert imp.duplicates == 0 and imp.lines.filter(include=True).count() == HOMES
        assert imports.warnings(imp) == []
        (summary,) = imports.month_summary(imp)
        assert (summary["count"], summary["total"]) == (HOMES, MONTH_TOTAL)
        assert _commit(w, imp)["new"] == HOMES
    assert _totals(w["conn"]) == {(2026, m): (HOMES, MONTH_TOTAL) for m in range(1, 13)}
    assert ImportBatch.objects.count() == 12


def test_the_same_month_again_is_all_flagged_and_needs_a_confirmation(w):
    _commit(w, _import(w, _csv((2026, 3))))
    again = _import(w, _csv((2026, 3)), name="march-again.csv")
    assert again.duplicates == HOMES
    assert not again.lines.filter(include=True).exists()
    assert set(again.lines.values_list("duplicate_kind", flat=True)) == {"same"}
    words = " ".join(imports.warnings(again))
    assert "likely the same statement twice" in words and "overlaps" in words
    with pytest.raises(BankFeedError, match="Check the warnings"):
        _commit(w, again)
    assert _commit(w, again, confirm=True)["new"] == 0
    assert _totals(w["conn"]) == {(2026, 3): (HOMES, MONTH_TOTAL)}


def test_an_overlapping_two_month_file_adds_only_the_new_month(w):
    _commit(w, _import(w, _csv((2026, 3))))
    both = _import(w, _csv((2026, 3), (2026, 4)), start=_month(3)[0], end=_month(4)[1])
    months = {m["month"].month: m for m in imports.month_summary(both)}
    assert months[3]["in_count"] == 0 and months[4]["in_count"] == HOMES
    assert months[3]["held_count"] == HOMES
    _commit(w, both, confirm=True)
    assert _totals(w["conn"]) == {(2026, 3): (HOMES, MONTH_TOTAL), (2026, 4): (HOMES, MONTH_TOTAL)}


def test_identical_lines_on_one_day_are_counted_not_merged(w):
    day = "2026-05-02"
    services.store_lines(
        w["conn"],
        [TransactionInfo("csv:pre", datetime.date(2026, 5, 2), 4000, TEXT)],
        source="csv",
        actor=w["board"],
    )
    data = ("Date,Description,Amount\n" + f"{day},{TEXT},{DUES}\n" * 3).encode()
    imp = _import(w, data)
    flags = list(imp.lines.order_by("row").values_list("duplicate_kind", "include"))
    assert flags == [("same", False), ("", True), ("", True)]
    _commit(w, imp, confirm=True)
    assert _totals(w["conn"]) == {(2026, 5): (3, 12000)}


def test_a_feed_line_with_other_text_is_only_a_possible_duplicate(w):
    services.store_lines(
        w["conn"],
        [TransactionInfo("sfin:1", datetime.date(2026, 6, 3), 4000, "DEPOSIT")],
        source="simplefin",
        actor=w["board"],
    )
    imp = _import(w, ("Date,Description,Amount\n" + f"2026-06-03,{TEXT},{DUES}\n").encode())
    line = imp.lines.get()
    assert line.duplicate_kind == "possible" and not line.include  # shown, a person decides
    imports.set_included(imp, [line.pk], actor=w["manager"])
    _commit(w, imp, confirm=True)
    assert _totals(w["conn"]) == {(2026, 6): (2, 8000)}


# --- Dates are the bank's, read one way for the whole column ---------------------------------


def test_day_month_ambiguity_is_shown_and_can_be_changed(w):
    data = b"Date,Description,Amount\n03/04/2026,DUES,40.00\n05/06/2026,DUES,40.00\n"
    imp = _import(w, data)
    assert imp.mapping["date_ambiguous"] and imp.mapping["date_example"] == [
        "03/04/2026",
        "March 4, 2026",
    ]
    assert any("read two ways" in x for x in imports.warnings(imp))
    imp = imports.set_mapping(
        imp,
        {"date": 0, "description": 1, "amount": 2, "date_format": "%d/%m/%Y"},
        actor=w["manager"],
    )
    assert sorted(imp.lines.values_list("posted_on", flat=True)) == [
        datetime.date(2026, 4, 3),
        datetime.date(2026, 6, 5),
    ]
    # A column one day over 12 settles it: no warning.
    clear = _import(w, b"Date,Description,Amount\n03/14/2026,DUES,40.00\n03/04/2026,DUES,40.00\n")
    assert not clear.mapping["date_ambiguous"]
    assert sorted(clear.lines.values_list("posted_on", flat=True))[0] == datetime.date(2026, 3, 4)


def test_mixed_date_formats_are_refused(w):
    imp = imports.start(
        w["conn"],
        SimpleUploadedFile(
            "mixed.csv", b"Date,Description,Amount\n13/04/2026,A,1\n04/13/2026,B,1\n"
        ),
        actor=w["manager"],
    )
    with pytest.raises(BankFeedError, match="mixes date formats"):
        imports.set_mapping(imp, {"date": 0, "description": 1, "amount": 2}, actor=w["manager"])


# --- The wrong month, reversed ----------------------------------------------------------------


def _deposit_and_matched_line(w, imp_lines_day, reference="D0042"):
    lot = LotFactory()
    payment = ledger_services.record_payment(
        lot=lot, amount_cents=4000, received_on=imp_lines_day, actor=w["manager"]
    )
    return acc.create_deposit(
        entry_ids=[payment.pk],
        deposited_on=imp_lines_day,
        bank_reference=reference,
        actor=w["board"],
    )


def test_a_wrong_month_file_is_caught_then_reversed_and_the_right_one_imported(w):
    for m in (8, 9):
        _commit(w, _import(w, _csv((2026, m))))
    # November chosen, October's file uploaded: flagged before anything moves.
    wrong = _import(
        w,
        _csv((2026, 10), extra=["2026-10-20,DEPOSIT D0042,40.00"]),
        start=_month(11)[0],
        end=_month(11)[1],
    )
    assert any("outside the statement period you chose" in x for x in imports.warnings(wrong))
    with pytest.raises(BankFeedError):
        _commit(w, wrong)
    _commit(w, wrong, confirm=True)  # the person confirmed anyway
    batch = ImportBatch.objects.get(statement=wrong)
    assert (batch.line_count, batch.money_in_cents) == (HOMES + 1, MONTH_TOTAL + 4000)
    assert batch.first_date == datetime.date(2026, 10, 1)
    # One line matched to a deposit (by its reference), one coded to a category.
    deposit = _deposit_and_matched_line(w, datetime.date(2026, 10, 20))
    line = BankTransaction.objects.get(statement_import=wrong, description="DEPOSIT D0042")
    matching.confirm(line, kind="deposit", object_id=deposit.pk, actor=w["manager"])
    coded = BankTransaction.objects.filter(statement_import=wrong, description=TEXT).first()
    coding.code_line(coded, GLCategory.objects.get(key="other_income"), actor=w["manager"])
    assert _totals(w["conn"])[(2026, 10)] == (HOMES + 1, MONTH_TOTAL + 4000)

    # The manager may only ask; owners never.
    with pytest.raises(Exception, match=r"bank_feed\.reverse_import"):
        reversal.reverse(batch, reason="October file, not November", actor=w["manager"])
    with pytest.raises(Exception, match=r"bank_feed\.request_reversal"):
        reversal.request_reversal(batch, reason="October file, not November", actor=w["owner"])
    req = reversal.request_reversal(batch, reason="October file, not November", actor=w["manager"])
    october = close.evaluate_month("2026-10")
    held = next(c for c in october.checks if c.key == "reversals")
    assert [i.key for i in held.items] == [f"reversal:{req.pk}"]

    done = reversal.reverse(
        batch, reason="October file, not November", actor=w["board"], from_request=req
    )
    assert (done.lines_voided, done.matches_undone, done.entries_reversed) == (HOMES + 1, 1, 1)
    assert (2026, 10) not in _totals(w["conn"])  # voided lines count nowhere
    assert BankTransaction.objects.filter(statement_import=wrong).count() == HOMES + 1  # kept
    assert not matching.active_matches().filter(transaction=line).exists()
    assert BankMatch.objects.filter(undoes__isnull=False).count() == 1
    reversing = GLEntry.objects.get(reverses__transaction=coded)
    assert reversing.posted_on == coded.posted_on and reversing.amount_cents == -4000
    assert line.pk not in {x.pk for x in matching.unmatched_lines()}
    assert not next(c for c in close.evaluate_month("2026-10").checks if c.key == "reversals").items
    with pytest.raises(BankFeedError, match="already reversed"):
        reversal.reverse(batch, reason="October file, not November", actor=w["board2"])

    # The right file, then October's own file again: neither is a duplicate of voided lines.
    right = _import(w, _csv((2026, 11)), start=_month(11)[0], end=_month(11)[1])
    assert right.duplicates == 0 and imports.warnings(right) == []
    _commit(w, right)
    again = _import(w, _csv((2026, 10)), start=_month(10)[0], end=_month(10)[1])
    assert again.duplicates == 0
    _commit(w, again)
    assert _totals(w["conn"]) == {(2026, m): (HOMES, MONTH_TOTAL) for m in (8, 9, 10, 11)}
    meta = json.dumps(
        [e.metadata for e in AuditEvent.objects.filter(action__startswith="bank_feed.import_rev")]
    )
    assert "October file" not in meta and TEXT not in meta
    reversed_event = AuditEvent.objects.get(action="bank_feed.import_reversed")
    assert reversed_event.metadata["lines"] == HOMES + 1


def test_closed_months_refuse_imports_and_reversals(w):
    imp = _import(w, _csv((2026, 10)))
    _commit(w, imp)
    batch = ImportBatch.objects.get(statement=imp)
    PeriodClose.objects.create(
        kind="month",
        period="2026-10",
        starts_on=datetime.date(2026, 10, 1),
        ends_on=datetime.date(2026, 10, 31),
        how="manual",
    )
    with pytest.raises(BankFeedError, match="reopens the month first"):
        reversal.reverse(batch, reason="Wrong statement imported", actor=w["board"])
    late = _import(w, ("Date,Description,Amount\n" + f"2026-10-30,LATE {TEXT},{DUES}\n").encode())
    line = late.lines.get()
    assert "closed month" in line.problem and not line.include
    imports.set_included(late, [line.pk], actor=w["manager"])
    with pytest.raises(BankFeedError, match="problem"):
        _commit(w, late, confirm=True)
    assert _totals(w["conn"]) == {(2026, 10): (HOMES, MONTH_TOTAL)}


def test_reversal_records_are_append_only_in_the_database(w):
    imp = _import(w, _csv((2026, 2)))
    _commit(w, imp)
    batch = ImportBatch.objects.get(statement=imp)
    reversal.reverse(batch, reason="February file twice by mistake", actor=w["board"])
    for table in (
        "ledger_importbatch",
        "ledger_importreversal",
        "ledger_banklinevoid",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {table}")  # nosec B608 - the fixed names above
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE ledger_importbatch SET line_count = 0")
    assert BankLineVoid.objects.count() == HOMES


# --- Owner money is never matched on the amount alone ----------------------------------------


def test_a_forty_dollar_deposit_needs_its_reference_to_be_suggested(w):
    day = datetime.date(2026, 7, 6)
    deposit = _deposit_and_matched_line(w, day, reference="D0077")
    services.store_lines(
        w["conn"],
        [
            TransactionInfo("csv:a", day, 4000, TEXT),
            TransactionInfo("csv:b", day, 4000, "DEPOSIT D0077"),
            TransactionInfo("csv:c", day, 4000, "DEPOSIT D00770"),
        ],
        source="csv",
        actor=w["board"],
    )
    rows = {r["line"].bank_id: r["candidates"] for r in matching.suggestions()}
    assert rows["csv:a"] == [] and rows["csv:c"] == []
    assert [(c.kind, c.object_id) for c in rows["csv:b"]] == [("deposit", deposit.pk)]
    line = BankTransaction.objects.get(bank_id="csv:a")
    with pytest.raises(BankFeedError, match="does not match"):
        matching.confirm(line, kind="deposit", object_id=deposit.pk, actor=w["manager"])
    matching.confirm(
        BankTransaction.objects.get(bank_id="csv:b"),
        kind="deposit",
        object_id=deposit.pk,
        actor=w["manager"],
    )
    deposit.refresh_from_db()
    assert deposit.deposited_on == day  # a match never moves a date


# --- A committed import is final (SEC-005) ---------------------------------------------------


def test_a_committed_import_and_its_lines_are_final(w):
    from core.append_only import AppendOnlyError
    from ledger.bankfeeds.models import StatementImport, StatementImportLine

    draft = _import(w, _csv((2026, 3)))
    imports.set_included(draft, [], actor=w["manager"])  # a preview still changes
    StatementImport.objects.filter(pk=draft.pk).update(missing_note="")
    imports.set_included(draft, draft.lines.values_list("pk", flat=True), actor=w["manager"])
    _commit(w, draft)
    imp = StatementImport.objects.get(pk=draft.pk)
    line = imp.lines.first()
    for attempt in (
        lambda: imp.save(),
        lambda: StatementImport.objects.filter(pk=imp.pk).update(missing_note="x"),
        lambda: StatementImport.objects.filter(pk=imp.pk).delete(),
        lambda: line.save(),
        lambda: line.delete(),
        lambda: imp.lines.update(include=False),
        lambda: imp.lines.all().delete(),
        lambda: StatementImportLine.objects.bulk_update([line], ["include"]),
    ):
        with pytest.raises(AppendOnlyError):
            attempt()
    with pytest.raises(BankFeedError, match="finished"):
        imports.discard(imp, actor=w["manager"])
    # The database refuses too, whatever code runs.
    for statement, params in (
        ("UPDATE ledger_statementimport SET missing_note = 'x' WHERE id = %s", [imp.pk]),
        ("UPDATE ledger_statementimport SET status = 'preview' WHERE id = %s", [imp.pk]),
        ("DELETE FROM ledger_statementimport WHERE id = %s", [imp.pk]),
        ("UPDATE ledger_statementimportline SET include = false WHERE id = %s", [line.pk]),
        ("DELETE FROM ledger_statementimportline WHERE id = %s", [line.pk]),
        (
            "INSERT INTO ledger_statementimportline (statement_id, row, posted_on, amount_cents,"
            " description, check_number, bank_id, duplicate_kind, duplicate_in_file, problem,"
            " include) VALUES (%s, 99, '2026-03-02', 100, '', '', 'x', '', false, '', true)",
            [imp.pk],
        ),
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(statement, params)
    imp.refresh_from_db()
    assert imp.status == "committed" and imp.lines.count() == HOMES


def test_a_discarded_import_is_final_but_its_preview_lines_go(w):
    from core.append_only import AppendOnlyError
    from ledger.bankfeeds.models import StatementImport

    imp = _import(w, _csv((2026, 4)))
    imports.discard(imp, actor=w["manager"])
    imp = StatementImport.objects.get(pk=imp.pk)
    assert imp.status == "discarded" and not imp.lines.exists()
    with pytest.raises(AppendOnlyError):
        imp.save()
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE ledger_statementimport SET status = 'preview' WHERE id = %s", [imp.pk]
        )


def test_the_runtime_role_cannot_delete_a_statement_import(w, app_role_connection):
    import psycopg

    imp = _import(w, _csv((2026, 5)))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_role_connection.execute("DELETE FROM ledger_statementimport WHERE id = %s", [imp.pk])
