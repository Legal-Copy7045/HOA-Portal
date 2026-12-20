"""D-CHAIN: the tamper-evident record chain over the append-only tables.

Sealing (key ranges and key lists, the watermark for rows still in flight),
verification that passes, and every kind of rewrite the database owner could
make detected: a changed row (triggers switched off, as only the owner
can), a deleted row, a row inserted among sealed ones, seals recomputed to
match (caught by the local and the off-site anchors), a missing tail. The
anchor holds hashes and counts only; the runtime role cannot change or remove
seals, anchors or results; a mismatch is audited, put on the incident
timeline and emailed, never repaired; System status shows the result."""

from __future__ import annotations

import io
import json
from io import StringIO

import pytest
from django.conf import settings
from django.core import mail
from django.core.management import CommandError, call_command
from django.db import connection

from audit.models import AuditEvent
from audit.services import record_event
from community.models import Role
from community.tests.factories import make_member
from core import offsite, record_chain
from core.append_only import AppendOnlyError
from core.models import (
    ChainAnchor,
    ChainEpoch,
    ChainSeal,
    ChainVerification,
    ChainWatermark,
    OpsEvent,
)
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db

AUDIT = "audit_auditevent"
TABLES = [AUDIT]


def _events(n: int) -> list[AuditEvent]:
    return [record_event("system.offsite_lock_set", metadata={"ok": bool(i % 2)}) for i in range(n)]


def _owner_sql(table: str, statement: str, params=()):
    """Run ``statement`` as the owner role with ``table``'s own triggers off
    (what only the database owner or a superuser can do), then on again."""
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(f'ALTER TABLE "{table}" DISABLE TRIGGER USER')
        cursor.execute(statement, params)
        cursor.execute(f'ALTER TABLE "{table}" ENABLE TRIGGER USER')


def _seal(**kw):
    return record_chain.seal_all(settle=record_chain.NO_WAIT, tables=kw.pop("tables", TABLES), **kw)


def _verify(**kw):
    return record_chain.verify(
        tables=kw.pop("tables", TABLES), use_offsite=kw.pop("offsite", False)
    )


class FakeBucket:
    """An S3 bucket with a lock: objects can be added, never replaced or removed."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def put_object(self, Bucket, Key, Body, **kw):
        if Key in self.objects:
            raise RuntimeError("locked")
        self.objects[Key] = Body

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(self, Bucket, Prefix, Delimiter=""):
        runs = sorted(
            {
                Prefix + k[len(Prefix) :].split("/", 1)[0] + "/"
                for k in self.objects
                if k.startswith(Prefix)
            }
        )
        return {"CommonPrefixes": [{"Prefix": r} for r in runs]}

    def get_paginator(self, name):
        bucket = self

        class Pages:
            def paginate(self, Bucket, Prefix):
                keys = sorted(k for k in bucket.objects if k.startswith(Prefix))
                yield {"Contents": [{"Key": k} for k in keys]}

        return Pages()


@pytest.fixture
def bucket(monkeypatch):
    fake = FakeBucket()
    monkeypatch.setattr(offsite, "configured", lambda: True)
    monkeypatch.setattr(offsite, "bucket", lambda: "oak-creek-backups")
    monkeypatch.setattr(offsite, "_client", lambda read_only=False: fake)
    monkeypatch.setattr(offsite, "_reader", lambda read_only=False: fake)
    return fake


# --- sealing and a clean verification ----------------------------------------------------


def test_sealing_links_every_row_and_verification_passes():
    _events(5)
    out = _seal()
    assert out["rows"] >= 5
    seal = ChainSeal.objects.get(chain=AUDIT)
    assert seal.seq == 1 and seal.mode == "seq" and seal.row_count == out["rows"]
    assert seal.prev_head == record_chain.genesis(seal.epoch, AUDIT)
    assert seal.to_pk == AuditEvent.objects.order_by("-pk").first().pk
    report = _verify()
    assert report.ok, report.problems
    assert report.chains == 1 and report.rows == seal.row_count
    # More rows make a second step that follows from the first.
    _events(2)
    _seal()
    second = ChainSeal.objects.get(chain=AUDIT, seq=2)
    assert second.prev_head == seal.head and second.from_pk == seal.to_pk
    assert second.total == seal.total + second.row_count
    assert _verify().ok


def test_nothing_new_makes_no_step():
    _events(1)
    _seal()
    assert _seal()["rows"] == 0
    assert ChainSeal.objects.filter(chain=AUDIT).count() == 1


def test_every_append_only_table_is_chained_except_the_chains_own():
    from core.db_roles import append_only_tables

    tables = set(record_chain.chained_tables())
    assert AUDIT in tables
    assert {"ledger_ledgerentry", "governance_secretchoice", "core_incident"} <= tables
    assert not tables & record_chain.OWN_TABLES
    assert set(append_only_tables()) - record_chain.OWN_TABLES == tables
    # Every one of them can be sealed and verified (types, keys, history tables).
    _events(1)
    record_chain.seal_all(settle=record_chain.NO_WAIT)
    report = record_chain.verify(use_offsite=False)
    assert report.ok, report.problems


def test_a_row_still_in_flight_waits_for_the_next_run(monkeypatch):
    """A sequential chain seals only up to the highest key the previous run
    saw, at least SETTLE ago, so a key taken by a transaction that commits
    later is never skipped (and then mistaken for an inserted row)."""
    import datetime

    from django.utils import timezone

    _events(2)
    t0 = timezone.now()
    # The first run seals nothing (BUG-003): it only takes the mark...
    assert record_chain.seal_all(tables=TABLES, now=t0)["rows"] == 0
    assert not ChainSeal.objects.filter(chain=AUDIT).exists()
    # ...and a run SETTLE later seals what was there then.
    t0 = t0 + record_chain.SETTLE
    record_chain.seal_all(tables=TABLES, now=t0)
    first = ChainSeal.objects.get(chain=AUDIT)
    _events(2)
    # Too soon after the last look: nothing more, the mark keeps its age.
    record_chain.seal_all(tables=TABLES, now=t0 + datetime.timedelta(minutes=1))
    assert ChainSeal.objects.filter(chain=AUDIT).count() == 1
    # The mark was taken at t0 (before the new rows): the next run sees them...
    later = t0 + record_chain.SETTLE + datetime.timedelta(minutes=1)
    record_chain.seal_all(tables=TABLES, now=later)
    assert ChainSeal.objects.filter(chain=AUDIT).count() == 1
    mark = ChainWatermark.objects.get(chain=AUDIT)
    assert mark.observed_max == AuditEvent.objects.order_by("-pk").first().pk
    # ...and seals them one run later.
    record_chain.seal_all(tables=TABLES, now=later + record_chain.SETTLE)
    second = ChainSeal.objects.get(chain=AUDIT, seq=2)
    assert second.from_pk == first.to_pk and second.to_pk == mark.observed_max
    assert _verify().ok


def test_the_first_run_never_seals_past_a_row_still_being_saved():
    """BUG-003: the first run used to seal up to the highest key at once, so
    a row whose transaction was still open (a lower key, committed a moment
    later) was then reported as inserted among sealed ones. Now the first
    run, like every run, seals only what it saw a settle time before."""
    import datetime

    from django.utils import timezone

    events = _events(3)
    late = events[1].pk
    # The middle key is taken but not committed yet: held aside, then saved.
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE TEMP TABLE held_row AS SELECT * FROM audit_auditevent WHERE id = %s", [late]
        )
    _owner_sql(AUDIT, "DELETE FROM audit_auditevent WHERE id = %s", [late])
    t0 = timezone.now()
    assert record_chain.seal_all(tables=TABLES, now=t0)["rows"] == 0
    assert not ChainSeal.objects.filter(chain=AUDIT).exists()
    with connection.cursor() as cursor:
        cursor.execute("INSERT INTO audit_auditevent SELECT * FROM held_row")
        cursor.execute("DROP TABLE held_row")
    # A run sooner than the settle time still waits.
    record_chain.seal_all(tables=TABLES, now=t0 + datetime.timedelta(minutes=1))
    assert not ChainSeal.objects.filter(chain=AUDIT).exists()
    record_chain.seal_all(tables=TABLES, now=t0 + record_chain.SETTLE)
    seal = ChainSeal.objects.get(chain=AUDIT)
    assert seal.to_pk >= events[2].pk and seal.row_count >= 3
    report = _verify()
    assert report.ok, report.problems


def test_no_settle_given_means_two_minutes_never_none():
    """BUG-003: a caller that gives no settle time (a new chain run) still
    waits: two minutes, never seal-what-is-there."""
    import datetime

    from django.utils import timezone

    _events(2)
    t0 = timezone.now()
    assert datetime.timedelta(minutes=2) == record_chain.MIN_SETTLE

    def run(at):
        return record_chain.seal_all(settle=None, tables=TABLES, now=at)["rows"]

    assert run(t0) == 0
    assert run(t0 + datetime.timedelta(minutes=1)) == 0
    assert run(t0 + record_chain.MIN_SETTLE) >= 2
    assert _verify().ok


@pytest.fixture
def uuid_table():
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE chain_test_uuid (id uuid PRIMARY KEY, word text)")
        cursor.execute(
            "INSERT INTO chain_test_uuid VALUES (gen_random_uuid(), 'one'), "
            "(gen_random_uuid(), 'two')"
        )
    return "chain_test_uuid"


def test_tables_keyed_out_of_order_are_sealed_by_key_list(uuid_table):
    _seal(tables=[uuid_table])
    seal = ChainSeal.objects.get(chain=uuid_table)
    assert seal.mode == "set" and len(seal.pks) == 2 and seal.from_pk is None
    with connection.cursor() as cursor:
        cursor.execute(f"INSERT INTO {uuid_table} VALUES (gen_random_uuid(), 'three')")  # nosec B608 - test table names, not input
    _seal(tables=[uuid_table])
    assert ChainSeal.objects.get(chain=uuid_table, seq=2).pks.__len__() == 1
    assert _verify(tables=[uuid_table]).ok
    with connection.cursor() as cursor:
        cursor.execute(f"UPDATE {uuid_table} SET word = 'TWO' WHERE word = 'two'")  # nosec B608 - test table names, not input
    report = _verify(tables=[uuid_table])
    assert not report.ok and "changed" in report.problems[0]
    with connection.cursor() as cursor:
        cursor.execute(f"DELETE FROM {uuid_table} WHERE word = 'three'")  # nosec B608 - test table names, not input
    report = _verify(tables=[uuid_table])
    assert any("gone" in p for p in report.problems)


# --- tampering is detected ---------------------------------------------------------------


def test_a_row_changed_by_the_owner_with_triggers_off_is_detected():
    events = _events(4)
    _seal()
    with pytest.raises(AppendOnlyError):
        AuditEvent.objects.filter(pk=events[1].pk).update(action="x")
    _owner_sql(
        AUDIT, "UPDATE audit_auditevent SET outcome = 'failure' WHERE id = %s", [events[1].pk]
    )
    report = _verify()
    assert not report.ok
    assert report.problems == [f"{AUDIT}: step 1: a sealed record was changed"]


def test_a_deleted_row_is_detected():
    events = _events(4)
    _seal()
    _owner_sql(AUDIT, "DELETE FROM audit_auditevent WHERE id = %s", [events[2].pk])
    report = _verify()
    assert not report.ok
    assert report.problems == [f"{AUDIT}: step 1: 1 sealed record(s) are gone"]


def test_a_row_inserted_among_sealed_ones_is_detected():
    first = _events(1)[0]
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_serial_sequence('audit_auditevent', 'id')")
        cursor.execute("SELECT nextval(%s)", [cursor.fetchone()[0]])
        gap = cursor.fetchone()[0]
    last = _events(1)[0]
    assert first.pk < gap < last.pk
    _seal()
    assert _verify().ok
    others = [c for c in record_chain.table_info(AUDIT).columns if c != "id"]
    cols = ", ".join(f'"{c}"' for c in others)
    _owner_sql(
        AUDIT,
        f"INSERT INTO audit_auditevent (id, {cols}) SELECT %s, {cols} FROM audit_auditevent"  # nosec B608 - test table names, not input
        " WHERE id = %s",
        [gap, first.pk],
    )
    report = _verify()
    assert not report.ok
    assert report.problems == [f"{AUDIT}: step 1: 1 record(s) were added among sealed ones"]


def test_seals_recomputed_to_match_are_caught_by_the_anchors(bucket):
    """The owner changes a row, then rewrites the chain's own tables to match:
    the local anchor and every off-site anchor still hold the old head."""
    events = _events(3)
    _seal()
    record_chain.anchor()
    assert _verify(offsite=True).ok
    _owner_sql(
        AUDIT, "UPDATE audit_auditevent SET outcome = 'failure' WHERE id = %s", [events[0].pk]
    )
    seal = ChainSeal.objects.get(chain=AUDIT)
    head = seal.prev_head
    info = record_chain.table_info(AUDIT)
    with connection.cursor() as cursor:
        cursor.execute(
            record_chain._select(AUDIT, info.pk, seal.columns).as_string(connection.connection)
            + " WHERE id <= %s ORDER BY id",
            [seal.to_pk],
        )
        for row in cursor.fetchall():
            head = record_chain.step(head, record_chain.row_hash(seal.columns, row[1:]))
    _owner_sql(
        "core_chainseal", "UPDATE core_chainseal SET head = %s WHERE id = %s", [head, seal.pk]
    )
    report = _verify(offsite=True)
    assert not report.ok
    assert all("differs from the" in p for p in report.problems), report.problems
    assert any("off-site anchor" in p for p in report.problems)
    assert any("the anchor of" in p for p in report.problems)
    # Removing the local anchor too leaves the off-site one, under its lock.
    _owner_sql("core_chainanchor", "DELETE FROM core_chainanchor")
    report = _verify(offsite=True)
    assert [p for p in report.problems if "off-site anchor" in p]


def test_a_removed_tail_with_its_seals_is_caught_by_the_off_site_anchor(bucket):
    events = _events(2)
    _seal()
    record_chain.anchor()
    _events(2)
    _seal()
    record_chain.anchor()
    assert _verify(offsite=True).ok
    last_two = AuditEvent.objects.filter(pk__gt=events[-1].pk).values_list("pk", flat=True)
    _owner_sql(AUDIT, "DELETE FROM audit_auditevent WHERE id = ANY(%s)", [list(last_two)])
    _owner_sql("core_chainseal", "DELETE FROM core_chainseal WHERE seq = 2")
    _owner_sql("core_chainanchor", "DELETE FROM core_chainanchor")
    report = _verify(offsite=True)
    assert not report.ok
    assert any(f"{AUDIT}: step 2 in the off-site anchor" in p for p in report.problems)


def test_a_broken_link_between_steps_is_detected():
    _events(1)
    _seal()
    _events(1)
    _seal()
    second = ChainSeal.objects.get(chain=AUDIT, seq=2)
    _owner_sql(
        "core_chainseal",
        "UPDATE core_chainseal SET prev_head = %s WHERE id = %s",
        ["0" * 64, second.pk],
    )
    report = _verify()
    assert f"{AUDIT}: step 2 does not follow from step 1" in report.problems


# --- the anchor --------------------------------------------------------------------------


def test_the_anchor_holds_hashes_and_counts_only(bucket):
    person = make_member(roles=[Role.SYSADMIN])
    record_event("system.offsite_lock_set", actor=person, metadata={"ok": True})
    _seal()
    row = record_chain.anchor()
    assert row.offsite_state == "written" and row.offsite_key.startswith("backups/record-chain/")
    body = bucket.objects[row.offsite_key]
    doc = json.loads(body)
    assert set(doc) == {"format", "epoch", "written_at", "chains"}
    for chain in doc["chains"]:
        assert set(chain) == {"table", "seq", "to_pk", "total", "head"}
    text = body.decode()
    assert person.email and person.email not in text
    assert person.email.split("@")[0] not in text
    assert row.chains == doc["chains"]
    # Under the bucket's lock: the same name is never replaced.
    with pytest.raises(RuntimeError):
        bucket.put_object(Bucket="b", Key=row.offsite_key, Body=b"{}")


def test_without_an_off_site_bucket_the_anchor_is_kept_here(monkeypatch):
    monkeypatch.setattr(offsite, "configured", lambda: False)
    _events(1)
    _seal()
    row = record_chain.anchor()
    assert row.offsite_state == "not configured" and row.offsite_key == ""
    assert ChainAnchor.objects.count() == 1


def test_an_unreachable_bucket_is_reported_not_hidden(monkeypatch):
    class Refusing:
        def put_object(self, **kw):
            raise RuntimeError("down")

    monkeypatch.setattr(offsite, "configured", lambda: True)
    monkeypatch.setattr(offsite, "bucket", lambda: "b")
    monkeypatch.setattr(offsite, "_client", lambda read_only=False: Refusing())
    _events(1)
    _seal()
    assert record_chain.anchor().offsite_state == "failed (RuntimeError)"


# --- the database role -------------------------------------------------------------------


@pytest.mark.parametrize(
    "table", ["core_chainepoch", "core_chainseal", "core_chainanchor", "core_chainverification"]
)
def test_the_runtime_role_cannot_change_or_remove_the_chain(table):
    role = settings.DB_APP_ROLE
    assert role
    with connection.cursor() as cursor:
        for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
            cursor.execute("SELECT has_table_privilege(%s, %s, %s)", [role, table, privilege])
            assert cursor.fetchone()[0] is False, (table, privilege)
        for privilege in ("SELECT", "INSERT"):
            cursor.execute("SELECT has_table_privilege(%s, %s, %s)", [role, table, privilege])
            assert cursor.fetchone()[0] is True, (table, privilege)
        cursor.execute(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal",
            [table],
        )
        assert f"{table}_append_only_row" in {r[0] for r in cursor.fetchall()}


def test_seals_and_results_cannot_be_changed_through_the_portal():
    _events(1)
    _seal()
    with pytest.raises(AppendOnlyError):
        ChainSeal.objects.update(head="0" * 64)
    with pytest.raises(AppendOnlyError):
        ChainSeal.objects.first().delete()


# --- the nightly job, alerts and System status -------------------------------------------


@pytest.fixture
def sysadmin():
    return make_member(roles=[Role.SYSADMIN], board=True)


def test_a_mismatch_is_audited_timelined_and_emailed_never_repaired(
    sysadmin, django_capture_on_commit_callbacks
):
    events = _events(2)
    _seal()
    record_chain.nightly()
    assert ChainVerification.objects.get().ok
    assert ChainAnchor.objects.count() == 1
    _owner_sql(
        AUDIT, "UPDATE audit_auditevent SET outcome = 'failure' WHERE id = %s", [events[0].pk]
    )
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        result = record_chain.nightly()
    assert result.ok is False and result.trigger == "nightly"
    assert any(p.startswith(f"{AUDIT}: step 1") for p in result.problems)
    # No anchor for a tampered state; nothing repaired.
    assert ChainAnchor.objects.count() == 1
    assert AuditEvent.objects.get(pk=events[0].pk).outcome == "failure"
    audit = AuditEvent.objects.filter(action="system.record_chain_mismatch").get()
    assert audit.outcome == "failure" and AUDIT in audit.metadata["tables"]
    assert OpsEvent.objects.filter(key="record_chain", state="problem").exists()
    assert any(sysadmin.email in m.to for m in mail.outbox)
    message = next(m for m in mail.outbox if sysadmin.email in m.to)
    assert "mismatch" in message.subject and "Nothing was repaired" in message.body


def test_a_new_chain_run_is_announced_once(sysadmin, django_capture_on_commit_callbacks):
    _events(1)
    record_chain.nightly()
    record_chain.start_epoch("restore")
    assert ChainEpoch.objects.count() == 2
    assert AuditEvent.objects.filter(action="system.record_chain_started").exists()
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert record_chain.notice_new_epoch() is True
    assert any("started again" in m.subject for m in mail.outbox)
    record_chain.nightly()
    assert record_chain.notice_new_epoch() is False
    # The new run sealed everything afresh and verifies.
    assert ChainVerification.objects.order_by("-id").first().ok


def test_the_health_check_and_the_system_status_card(client, sysadmin):
    from core import health

    ok, detail = record_chain.health()
    assert ok and "Not verified yet" in detail
    _events(1)
    record_chain.nightly()
    ok, detail = record_chain.health()
    assert ok and detail.startswith("Verified")
    assert "record_chain" in {r.key for r in health.run_checks()}
    client.force_login(sysadmin)
    page = ops_page(client, "system_status").content.decode()
    assert 'id="record-chain"' in page and "All records match" in page


def test_a_failed_result_fails_the_health_check():
    ChainVerification.objects.create(
        ok=False, offsite="none yet", problems=["x: y"], trigger="nightly"
    )
    ok, detail = record_chain.health()
    assert not ok and "Mismatch found" in detail


def test_the_command_verifies_and_fails_on_a_mismatch(sysadmin):
    events = _events(2)
    _seal()  # the command's own sealing run seals only settled records (BUG-003)
    out = StringIO()
    call_command("verify_record_chain", "--no-offsite", stdout=out)
    assert "All records match" in out.getvalue()
    _owner_sql(AUDIT, "DELETE FROM audit_auditevent WHERE id = %s", [events[0].pk])
    with pytest.raises(CommandError, match="Mismatch"):
        call_command(
            "verify_record_chain", "--no-seal", "--no-offsite", stdout=StringIO(), stderr=StringIO()
        )
    assert ChainVerification.objects.order_by("-id").first().trigger == "command"


def test_start_record_chain_command_starts_a_new_run():
    _events(1)
    record_chain.seal_all(settle=record_chain.NO_WAIT)
    out = StringIO()
    call_command("start_record_chain", "--reason", "restore", stdout=out)
    assert ChainEpoch.objects.order_by("-id").first().reason == "restore"
    assert "New record chain run started" in out.getvalue()


def test_the_masked_copy_drops_the_chain_tables():
    from core import maskcopy_fields as F

    for label in (
        "core.ChainEpoch",
        "core.ChainSeal",
        "core.ChainAnchor",
        "core.ChainVerification",
    ):
        assert label in F.DROPPED and label in F.DROP_ORDER


def test_an_emptied_chain_beside_older_off_site_anchors_is_announced(
    bucket, sysadmin, django_capture_on_commit_callbacks
):
    """The chain's own tables emptied (or a demo reseed): nothing local to
    compare with, but the off-site bucket still holds the earlier run."""
    _events(1)
    record_chain.nightly()
    assert any(k.startswith("backups/record-chain/") for k in bucket.objects)
    for table in (
        "core_chainverification",
        "core_chainanchor",
        "core_chainseal",
        "core_chainepoch",
    ):
        _owner_sql(table, f'DELETE FROM "{table}"')  # nosec B608 - test table names, not input
    record_chain.seal_all(settle=record_chain.NO_WAIT)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert record_chain.notice_new_epoch() is True
    assert any("started again" in m.subject for m in mail.outbox)


# --- 0.125.1: the hourly seal reads every table at once and skips idle chains ---------------
# One table at a time it cost about 2.8 s an hour for the 384 chained tables (three catalog
# queries and five more per table), which the 18-month simulation runs 24 times a simulated day:
# about 15 hours, so the weekly full check's simulation timed out from early December.


def _table_info_one_by_one(table: str):
    """The pre-0.125.1 reading, kept here to show the batched one gives the same answer."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = %s ORDER BY column_name",
            [table],
        )
        columns = [row[0] for row in cursor.fetchall()]
        cursor.execute(
            "SELECT a.attname FROM pg_index i JOIN pg_attribute a"
            " ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)"
            " WHERE i.indrelid = %s::regclass AND i.indisprimary",
            [f'"{table}"'],
        )
        (pk,) = [row[0] for row in cursor.fetchall()]
        cursor.execute(
            "SELECT data_type, column_default, is_identity FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = %s AND column_name = %s",
            [table, pk],
        )
        data_type, default, identity = cursor.fetchone()
    sequential = data_type in ("integer", "bigint", "smallint") and (
        identity == "YES" or str(default or "").startswith("nextval(")
    )
    return record_chain.TableInfo(table, pk, sequential, columns)


def test_reading_every_table_at_once_gives_the_same_keys_and_columns():
    tables = record_chain.chained_tables()
    infos = record_chain.table_infos([*tables, "no_such_table"])
    assert "no_such_table" not in infos
    assert set(infos) == set(tables)
    for table in tables:
        assert infos[table] == _table_info_one_by_one(table), table
        assert record_chain.table_info(table) == infos[table]
    with pytest.raises(record_chain.ChainError, match="missing"):
        record_chain.table_info("no_such_table")


def test_an_hourly_seal_with_nothing_new_is_a_few_queries_for_every_table(
    django_assert_max_num_queries,
):
    """Fast enough for the simulation: a run where no chain has new rows reads
    the catalog, the seals, the watermarks and every table's highest key in a
    few queries, whatever the number of tables (was about 3,500)."""
    import datetime

    from django.utils import timezone

    _events(2)
    now = timezone.now()
    record_chain.seal_all(now=now)  # takes the marks
    record_chain.seal_all(now=now + record_chain.SETTLE)  # seals what was there
    record_chain.seal_all(now=now + 2 * record_chain.SETTLE)  # marks see nothing new
    assert len(record_chain.chained_tables()) > 300
    marks = dict(ChainWatermark.objects.values_list("chain", "observed_at"))
    steps = ChainSeal.objects.count()
    with django_assert_max_num_queries(50):  # 37 today: the five key-list chains read their keys
        result = record_chain.seal_all(now=now + 3 * record_chain.SETTLE)
    assert result["rows"] == 0
    assert ChainSeal.objects.count() == steps
    # The idle chains' watermarks are left alone (an older mark only lets a later run seal
    # sooner what it already waited for); only the unkeyed-by-sequence chains are read again.
    assert dict(ChainWatermark.objects.values_list("chain", "observed_at")) == marks
    # A chain that gets rows again seals them exactly as before: seen first, sealed one run later.
    later = now + 3 * record_chain.SETTLE + datetime.timedelta(hours=5)
    _events(3)
    assert record_chain.seal_all(now=later)["rows"] == 0
    assert ChainWatermark.objects.get(chain=AUDIT).observed_at == later
    assert record_chain.seal_all(now=later + record_chain.SETTLE)["rows"] >= 3
    last = ChainSeal.objects.filter(chain=AUDIT).order_by("-seq").first()
    assert last.to_pk == AuditEvent.objects.order_by("-pk").first().pk
    assert _verify().ok


def test_the_batched_seal_makes_the_same_chain_as_one_table_at_a_time():
    """Same tables, same steps, same rows: seal_all (batched, idle chains skipped) and
    seal_table on each table in turn seal identical ranges, and both chains verify."""
    from django.utils import timezone

    first = record_chain.current_epoch() or record_chain.start_epoch("first")
    batched_run = record_chain.start_epoch("restore")  # now the current run (audited first)
    _events(3)
    tables = record_chain.chained_tables()
    record_chain.seal_all(settle=record_chain.NO_WAIT)
    record_chain.seal_all(settle=record_chain.NO_WAIT)  # nothing new: no second step anywhere

    def steps(epoch):
        return {
            s.chain: (
                s.seq,
                s.mode,
                s.from_pk,
                s.to_pk,
                sorted(s.pks or []),
                s.row_count,
                s.columns,
            )
            for s in ChainSeal.objects.filter(epoch=epoch)
        }

    batched = steps(batched_run.epoch)
    assert AUDIT in batched and all(v[0] == 1 for v in batched.values())
    for table in tables:
        record_chain.seal_table(table, first.epoch, settle=record_chain.NO_WAIT, now=timezone.now())
    assert steps(first.epoch) == batched
    report = record_chain.verify(use_offsite=False)
    assert report.ok, report.problems
