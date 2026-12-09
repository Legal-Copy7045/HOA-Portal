"""Guard (0.88.0, after 0.86.0's community 0046 shipped without the owner's
approval or a new chain run): no migration may drop, rename or retype a
column of an append-only table, or change or delete its rows, unless it is
listed in ``core.chain_restarts.KNOWN`` with its release and declares
``CHAIN_RESTART = "<reason>"`` at the top of its file (the ones that shipped
before this guard are listed only). See docs/claude/architecture.md."""

import pytest
from django.db import migrations, models
from django.db.migrations.loader import MigrationLoader

from core import chain_restarts

# Shipped before this guard existed: listed in KNOWN, no marker in the file
# (an applied migration is never edited).
SHIPPED_WITHOUT_MARKER = {("community", "0046_one_delivery_choice")}


@pytest.fixture(scope="module")
def found():
    return chain_restarts.scan()


def test_every_migration_that_breaks_a_chain_is_known_and_marked(found):
    loader = MigrationLoader(None, ignore_no_migrations=True)
    unknown = sorted(set(found) - set(chain_restarts.KNOWN))
    assert unknown == [], (
        "These migrations change an append-only table's sealed columns or rows: they need the "
        "owner's approval, CHAIN_RESTART = '<reason>' in the file, an entry in "
        f"core/chain_restarts.py KNOWN and the release note for a new records run: {unknown}"
    )
    for key in found:
        if key in SHIPPED_WITHOUT_MARKER:
            continue
        module = __import__(type(loader.disk_migrations[key]).__module__, fromlist=["x"])
        assert str(getattr(module, "CHAIN_RESTART", "")).strip(), key


def test_known_entries_are_real_and_name_their_tables(found):
    from core.db_roles import append_only_tables

    tables = append_only_tables()
    for key, known in chain_restarts.KNOWN.items():
        assert key in found, f"{key} no longer breaks a chain: remove it from KNOWN"
        assert known.release and known.why and known.tables <= tables, key


def test_0_86_0_community_0046_is_the_one_we_know():
    known = chain_restarts.KNOWN[("community", "0046_one_delivery_choice")]
    assert known.release == "0.86.0"
    assert known.tables == {"community_historicalcontactprofile"}


def _state():
    loader = MigrationLoader(None, ignore_no_migrations=True)
    return loader.project_state(("community", "0046_one_delivery_choice"), at_end=True)


class _M:
    def __init__(self, *operations):
        self.operations = list(operations)


def _keeps(row):  # pragma: no cover - read by inspect only
    return row


def test_the_detector_sees_each_kind_of_change():
    state = _state()
    remove = migrations.RemoveField("historicalperson", "display_name")
    rename = migrations.RenameField("historicalperson", "display_name", "name")
    retype = migrations.AlterField("historicalperson", "display_name", models.IntegerField())
    longer = migrations.AlterField(
        "historicalperson", "display_name", models.CharField(max_length=400)
    )
    sql = migrations.RunSQL("UPDATE community_historicalperson SET display_name = 'x'")
    trigger = migrations.RunSQL("CREATE TRIGGER t BEFORE UPDATE ON community_historicalperson")
    ordinary = migrations.RemoveField("lot", "street_address")
    assert chain_restarts.breaking_operations("community", _M(remove), state)
    assert chain_restarts.breaking_operations("community", _M(rename), state)
    assert chain_restarts.breaking_operations("community", _M(retype), state)
    assert chain_restarts.breaking_operations("community", _M(sql), state)
    assert not chain_restarts.breaking_operations("community", _M(longer), state)
    assert not chain_restarts.breaking_operations("community", _M(trigger), state)
    assert not chain_restarts.breaking_operations("community", _M(ordinary), state)


def test_the_detector_reads_runpython_writes_but_not_inserts():
    def rewrite(apps, schema_editor):  # pragma: no cover - read by inspect only
        History = apps.get_model("community", "HistoricalPerson")
        for row in History.objects.all():
            row.display_name = "x"
            row.save()

    def insert(apps, schema_editor):  # pragma: no cover - read by inspect only
        History = apps.get_model("community", "HistoricalPerson")
        History.objects.create(display_name="x")

    def mutable(apps, schema_editor):  # pragma: no cover - read by inspect only
        Lot = apps.get_model("community", "Lot")
        Lot.objects.update(street_address="")

    state = _state()
    assert chain_restarts.breaking_operations("community", _M(migrations.RunPython(rewrite)), state)
    assert not chain_restarts.breaking_operations(
        "community", _M(migrations.RunPython(insert)), state
    )
    assert not chain_restarts.breaking_operations(
        "community", _M(migrations.RunPython(mutable)), state
    )


def test_a_mismatch_is_expected_only_when_every_problem_is_a_known_dropped_column():
    missing = (
        "community_historicalcontactprofile: 2 sealed column(s) no longer exist; its records "
        "cannot be checked (a schema change needs a new chain run)"
    )
    other = "community_historicalperson: step 3 does not follow from step 2"
    elsewhere = missing.replace("historicalcontactprofile", "historicalperson")
    assert [k.release for k in chain_restarts.expected_mismatch([missing])] == ["0.86.0"]
    assert chain_restarts.expected_mismatch([missing, other]) == []
    assert chain_restarts.expected_mismatch([elsewhere]) == []
    assert chain_restarts.expected_mismatch([]) == []
