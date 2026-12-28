"""The board may name another teller for an open amendment ballot whose teller can't
finish the count (``governance.amendments.teller_problem``), until every question is
certified. Everything else about an open ballot stays fixed, as 0052 made it."""

from django.db import migrations

_FREEZE = """
CREATE OR REPLACE FUNCTION governance_freeze_amendment_ballot() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'draft' THEN
            RAISE EXCEPTION 'An open amendment ballot is never deleted'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN OLD;
    END IF;
    IF OLD.status <> 'draft' AND (
        NEW.status IS DISTINCT FROM OLD.status
        OR NEW.title IS DISTINCT FROM OLD.title
        OR NEW.purpose IS DISTINCT FROM OLD.purpose
        OR NEW.meeting_id IS DISTINCT FROM OLD.meeting_id
        OR __TELLER__
        OR NEW.closes_at IS DISTINCT FROM OLD.closes_at
        OR NEW.opened_at IS DISTINCT FROM OLD.opened_at
        OR NEW.opened_by_id IS DISTINCT FROM OLD.opened_by_id
        OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id
        OR NEW.created_at IS DISTINCT FROM OLD.created_at
    ) THEN
        RAISE EXCEPTION 'An amendment ballot is fixed once it opens'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$ LANGUAGE plpgsql;
"""

# Another teller, never none, and only while a question's count is still to be certified.
_UNTIL_CERTIFIED = """(NEW.teller_id IS DISTINCT FROM OLD.teller_id AND (
            NEW.teller_id IS NULL
            OR NOT EXISTS (
                SELECT 1 FROM governance_amendment a
                WHERE a.ballot_id = OLD.id AND NOT EXISTS (
                    SELECT 1 FROM governance_amendmentreviewcertificate c
                    WHERE c.vote_id = a.vote_id
                )
            )
        ))"""


class Migration(migrations.Migration):
    dependencies = [("governance", "0067_decision_record_outcome")]

    operations = [
        migrations.RunSQL(
            _FREEZE.replace("__TELLER__", _UNTIL_CERTIFIED),
            _FREEZE.replace("__TELLER__", "NEW.teller_id IS DISTINCT FROM OLD.teller_id"),
        ),
    ]
