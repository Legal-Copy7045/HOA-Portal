"""Release review R-3 (0.83.0): an election's quorum snapshot is fixed in the
database too, as a vote's is (D6, migration 0002; D175, migration 0034). Once
voting has opened, the homes counted (``eligible_lots``) and the homes left
out for having no owner (``homes_not_counted``) cannot change. The services
never change them; this is the backstop. Like the other election triggers it
needs no grant: the runtime role cannot alter or drop it."""

from django.db import migrations

SQL = """
CREATE OR REPLACE FUNCTION governance_election_eligibility_frozen() RETURNS trigger AS $$
BEGIN
  IF OLD.state <> 'nominations' AND (
       NEW.eligible_lots IS DISTINCT FROM OLD.eligible_lots
    OR NEW.homes_not_counted IS DISTINCT FROM OLD.homes_not_counted
  ) THEN
    RAISE EXCEPTION 'election %: the homes counted are fixed once voting opens', OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS governance_election_eligibility_frozen ON governance_election;
CREATE TRIGGER governance_election_eligibility_frozen BEFORE UPDATE ON governance_election
  FOR EACH ROW EXECUTE FUNCTION governance_election_eligibility_frozen();
"""

REVERSE = """
DROP TRIGGER IF EXISTS governance_election_eligibility_frozen ON governance_election;
DROP FUNCTION IF EXISTS governance_election_eligibility_frozen();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("governance", "0035_household_member_label"),
    ]

    operations = [migrations.RunSQL(SQL, REVERSE)]
