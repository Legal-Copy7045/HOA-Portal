"""One migrated test database per run, copied for each xdist worker (D160,
core/tests/template_db.py). Under xdist (CI, run.py check) the last test
checks this worker's own copy: it is a copy of this run's template and has
the append-only triggers and the runtime role's grants."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.db import connection

from core.tests import template_db


def test_the_template_is_named_after_the_test_database_without_the_worker():
    assert template_db.template_name("test_hoa_gw3", "gw3") == "test_hoa_template"
    assert template_db.template_name("test_hoa_b057_gw12", "gw12") == "test_hoa_b057_template"
    assert template_db.template_name("test_hoa", "gw0") == "test_hoa_template"


def test_the_lock_key_is_stable_and_a_signed_64_bit_number():
    key = template_db.lock_key("test_hoa_template")
    assert key == template_db.lock_key("test_hoa_template")
    assert key != template_db.lock_key("test_other_template")
    assert -(2**63) <= key < 2**63


def test_only_xdist_workers_with_migrations_use_the_template(monkeypatch):
    worker = SimpleNamespace(workerinput={"workerid": "gw0", "testrunuid": "r"})
    plain = SimpleNamespace()
    monkeypatch.delenv("HOA_TEST_DB_TEMPLATE", raising=False)
    assert template_db.wanted(worker, {"default"}, True, False)
    assert not template_db.wanted(plain, {"default"}, True, False)  # one process
    assert not template_db.wanted(worker, {"default"}, False, False)  # --nomigrations
    assert not template_db.wanted(worker, {"default"}, True, True)  # --reuse-db
    assert not template_db.wanted(worker, {"default", "other"}, True, False)
    monkeypatch.setenv("HOA_TEST_DB_TEMPLATE", "0")
    assert not template_db.wanted(worker, {"default"}, True, False)


@pytest.mark.django_db
def test_this_workers_copy_has_the_triggers_and_the_grants(request, settings):
    """The copy is the migrated database: the append-only trigger on the audit
    log and the runtime role's insert-but-never-update grant are in it."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_trigger WHERE tgrelid = 'audit_auditevent'::regclass"
            " AND NOT tgisinternal"
        )
        assert cursor.fetchone()[0] >= 1
        cursor.execute(
            "SELECT has_table_privilege(%s, 'audit_auditevent', 'INSERT'),"
            " has_table_privilege(%s, 'audit_auditevent', 'UPDATE'),"
            " has_table_privilege(%s, 'audit_auditevent', 'DELETE')",
            [settings.DB_APP_ROLE] * 3,
        )
        assert cursor.fetchone() == (True, False, False)
    workerinput = getattr(request.config, "workerinput", None)
    if workerinput is None or not template_db.wanted(request.config, {"default"}, True, False):
        return  # one process: pytest-django's own migrated database, checked above
    name = connection.settings_dict["NAME"]
    assert name.endswith("_" + workerinput["workerid"])
    template = template_db.template_name(name, workerinput["workerid"])
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s",
            [template],
        )
        assert cursor.fetchone() == (workerinput["testrunuid"],)
