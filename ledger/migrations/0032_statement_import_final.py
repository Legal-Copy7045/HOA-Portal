"""SEC-005 (0.48.0 review): a committed statement import and its lines are
never changed. A committed or discarded import row refuses UPDATE, a committed
one DELETE; the lines of a committed import refuse INSERT, UPDATE and DELETE.
The runtime role also has no DELETE on ledger_statementimport (core.db_roles)."""

from django.db import migrations

SQL = """
CREATE OR REPLACE FUNCTION ledger_statementimport_final() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status = 'committed' THEN
      RAISE EXCEPTION 'statement import % is committed and cannot be deleted', OLD.id
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN OLD;
  END IF;
  IF OLD.status IN ('committed', 'discarded') THEN
    RAISE EXCEPTION 'statement import % is % and cannot be changed', OLD.id, OLD.status
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER ledger_statementimport_final BEFORE UPDATE OR DELETE ON ledger_statementimport
  FOR EACH ROW EXECUTE FUNCTION ledger_statementimport_final();

CREATE OR REPLACE FUNCTION ledger_statementimportline_final() RETURNS trigger AS $$
DECLARE
  parent bigint;
BEGIN
  IF TG_OP = 'INSERT' THEN
    parent := NEW.statement_id;
  ELSE
    parent := OLD.statement_id;
  END IF;
  IF EXISTS (
    SELECT 1 FROM ledger_statementimport WHERE id = parent AND status = 'committed'
  ) OR (TG_OP = 'UPDATE' AND NEW.statement_id IS DISTINCT FROM OLD.statement_id) THEN
    RAISE EXCEPTION 'the lines of committed statement import % cannot be changed', parent
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER ledger_statementimportline_final
  BEFORE INSERT OR UPDATE OR DELETE ON ledger_statementimportline
  FOR EACH ROW EXECUTE FUNCTION ledger_statementimportline_final();
"""

REVERSE = """
DROP TRIGGER IF EXISTS ledger_statementimportline_final ON ledger_statementimportline;
DROP FUNCTION IF EXISTS ledger_statementimportline_final();
DROP TRIGGER IF EXISTS ledger_statementimport_final ON ledger_statementimport;
DROP FUNCTION IF EXISTS ledger_statementimport_final();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0031_year_end_resolutions"),
    ]

    operations = [migrations.RunSQL(sql=SQL, reverse_sql=REVERSE)]
