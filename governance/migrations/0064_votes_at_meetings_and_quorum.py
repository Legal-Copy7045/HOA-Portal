"""Votes and elections of owners' meetings (68 Pa.C.S. §§ 5303(f), 5309(a)):
an election keeps the quorum it opened with and whether it was met, a vote
whether its share is exactly two-thirds, and a ballot that a proxy holder cast
it. The two database triggers that fix a vote's and an election's rules once
voting opens cover the new fields."""

from django.db import migrations, models

VOTE = """
CREATE OR REPLACE FUNCTION governance_vote_freeze() RETURNS trigger AS $$
BEGIN
  IF OLD.status <> 'draft' AND (
       NEW.kind IS DISTINCT FROM OLD.kind
    OR NEW.secret IS DISTINCT FROM OLD.secret
    OR NEW.quorum_percent IS DISTINCT FROM OLD.quorum_percent
    OR NEW.pass_percent IS DISTINCT FROM OLD.pass_percent
    OR NEW.pass_two_thirds IS DISTINCT FROM OLD.pass_two_thirds
    OR NEW.threshold_basis IS DISTINCT FROM OLD.threshold_basis
    OR NEW.vote_type IS DISTINCT FROM OLD.vote_type
    OR NEW.eligible_lots IS DISTINCT FROM OLD.eligible_lots
    OR NEW.homes_not_counted IS DISTINCT FROM OLD.homes_not_counted
    OR NEW.rules_citation IS DISTINCT FROM OLD.rules_citation
    OR NEW.opened_at IS DISTINCT FROM OLD.opened_at
  ) THEN
    RAISE EXCEPTION 'vote % is open or closed: its rules are fixed', OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.status = 'closed' AND NEW.status IS DISTINCT FROM OLD.status THEN
    RAISE EXCEPTION 'vote % is closed and cannot reopen', OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

VOTE_BEFORE = """
CREATE OR REPLACE FUNCTION governance_vote_freeze() RETURNS trigger AS $$
BEGIN
  IF OLD.status <> 'draft' AND (
       NEW.kind IS DISTINCT FROM OLD.kind
    OR NEW.secret IS DISTINCT FROM OLD.secret
    OR NEW.quorum_percent IS DISTINCT FROM OLD.quorum_percent
    OR NEW.pass_percent IS DISTINCT FROM OLD.pass_percent
    OR NEW.threshold_basis IS DISTINCT FROM OLD.threshold_basis
    OR NEW.vote_type IS DISTINCT FROM OLD.vote_type
    OR NEW.eligible_lots IS DISTINCT FROM OLD.eligible_lots
    OR NEW.homes_not_counted IS DISTINCT FROM OLD.homes_not_counted
    OR NEW.rules_citation IS DISTINCT FROM OLD.rules_citation
    OR NEW.opened_at IS DISTINCT FROM OLD.opened_at
  ) THEN
    RAISE EXCEPTION 'vote % is open or closed: its rules are fixed', OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.status = 'closed' AND NEW.status IS DISTINCT FROM OLD.status THEN
    RAISE EXCEPTION 'vote % is closed and cannot reopen', OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

ELECTION = """
CREATE OR REPLACE FUNCTION governance_election_eligibility_frozen() RETURNS trigger AS $$
BEGIN
  IF OLD.state <> 'nominations' AND (
       NEW.eligible_lots IS DISTINCT FROM OLD.eligible_lots
    OR NEW.homes_not_counted IS DISTINCT FROM OLD.homes_not_counted
    OR NEW.quorum_percent IS DISTINCT FROM OLD.quorum_percent
  ) THEN
    RAISE EXCEPTION 'election %: the homes counted and the quorum are fixed once voting opens', OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF OLD.state = 'certified' AND NEW.quorum_met IS DISTINCT FROM OLD.quorum_met THEN
    RAISE EXCEPTION 'election %: its certified result is fixed', OLD.id
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
"""

ELECTION_BEFORE = """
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
"""


class Migration(migrations.Migration):
    dependencies = [
        ("governance", "0063_ballot_link_send_id"),
    ]

    operations = [
        migrations.AddField(
            model_name="ballot",
            name="by_proxy",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddField(
            model_name="election",
            name="quorum_met",
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="election",
            name="quorum_percent",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="vote",
            name="pass_two_thirds",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.RunSQL(VOTE, VOTE_BEFORE),
        migrations.RunSQL(ELECTION, ELECTION_BEFORE),
    ]
