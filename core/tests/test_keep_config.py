"""keep_config around a demo reseed (D53, D-RESEED): the association's
configuration (saved service keys exactly as stored, Testers, settings,
features, security level, setup mode, server settings) survives an export
and import into an emptied database; community data never leaves; every
model is classified; the import is audited by group name, never a value."""

from __future__ import annotations

import io
import json

import pytest
from django.apps import apps
from django.core.management import CommandError, call_command
from django.db import connection

from accounts import keep_logins
from accounts.models import User
from audit.models import AuditEvent
from comms.models import PaperMailSettings, PushSubscription, Tester
from community import services
from community.models import CommunityProfile, ContactProfile, GoverningRule, Lot, Person, Role
from community.tests.factories import make_member
from core import credentials, delayed, keep_config, security_level, setup_mode
from core.credential_checks import TestResult as Result
from core.models import (
    BackupSchedule,
    CredentialChange,
    CredentialDecision,
    CredentialValue,
    DelayedAction,
    FeatureSetting,
)
from core.policy import SYSTEM
from core.scoping import system_access
from ledger.models import LetterTemplate

pytestmark = pytest.mark.django_db

STRIPE_KEY = "rk_" + "test_TESTONLYfictional000111222"  # fictional, never a real key
ACCOUNT = "acct_TESTONLYaaaa1111"


# --- One place decides what is configuration ---------------------------------------------


def test_every_model_is_classified_once():
    """A new model forces a decision: configuration, kept with the logins, or reset."""
    unclassified = [m._meta.label for m in apps.get_models() if not keep_config.classification(m)]
    assert unclassified == [], f"classify in core/keep_config.py: {unclassified}"
    config = {label for label, _ in keep_config.CONFIG_MODELS}
    assert len(config) == len(keep_config.CONFIG_MODELS)
    assert not config & keep_config.RESET_MODELS
    assert not config & keep_config.KEPT_WITH_LOGINS
    assert not keep_config.RESET_MODELS & keep_config.KEPT_WITH_LOGINS
    # Every name listed is a real model (no stale entries).
    for label in config | keep_config.RESET_MODELS | keep_config.KEPT_WITH_LOGINS:
        apps.get_model(label)


def test_configuration_points_only_at_configuration_or_logins():
    config = [label for label, _ in keep_config.CONFIG_MODELS]
    for position, label in enumerate(config):
        model = apps.get_model(label)
        for f in model._meta.concrete_fields:
            if not f.is_relation:
                continue
            target = f.related_model._meta.label
            cleared = keep_config.ACTIVITY_FIELDS.get(label, {})
            if f.name in cleared:  # exported empty: never points at reset data
                assert cleared[f.name] is None, (label, f.name)
                continue
            assert target == "accounts.User" or target in config[: position + 1], (label, f.name)


def test_every_delayed_action_kind_is_classified():
    import core.backup_schedule
    import core.board_matrix
    import core.rule_guard  # noqa: F401
    import documents.retention  # noqa: F401
    import operations.vendor_onboarding  # noqa: F401

    kinds = set(delayed.HANDLERS)
    assert kinds <= keep_config.CONFIG_DELAYED_KINDS | keep_config.DATA_DELAYED_KINDS, kinds
    assert not keep_config.CONFIG_DELAYED_KINDS & keep_config.DATA_DELAYED_KINDS


# --- Round trip --------------------------------------------------------------------------


def _wipe(labels, users=()):
    """What emptying the database does to these tables (append-only triggers
    off inside the test's transaction, rolled back afterwards)."""
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")  # no pending checks before ALTER
        for label in reversed(labels):
            table = apps.get_model(label)._meta.db_table
            cursor.execute(f'ALTER TABLE "{table}" DISABLE TRIGGER USER')  # nosec B608
            cursor.execute(f'DELETE FROM "{table}"')  # nosec B608
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute(f'ALTER TABLE "{table}" ENABLE TRIGGER USER')  # nosec B608
        for user in users:
            cursor.execute("UPDATE community_person SET user_id = NULL WHERE user_id = %s", [user])
            cursor.execute("DELETE FROM accounts_user WHERE id = %s", [user])


@pytest.fixture
def world(settings):
    settings.SEED_DEMO_ALLOWED = True
    admin = make_member(roles=[Role.SYSADMIN], email="real.admin@portal-test.invalid")
    # Keys and connections: the first Stripe keys, sealed and in use (D135).
    change = credentials.save(
        admin, "stripe", {"STRIPE_SECRET_KEY": STRIPE_KEY}, test=Result(True, "ok", "ok", ACCOUNT)
    )
    # A demo persona (demo mode) approved a later change: not a kept login.
    demo_person = services.record_person(
        display_name="Avery Applewood (demo)", email="demo001@example.com", actor=SYSTEM
    )
    demo_user = User.objects.create_user("demo-board0@example.com")
    services.link_login(demo_person, demo_user, actor=SYSTEM)
    approved = CredentialChange.objects.create(
        service="ai", requested_by=admin, approvals_needed=1, wait_hours=0
    )
    CredentialValue.objects.create(
        change=approved, name="GEMINI_API_KEY", ciphertext=b"\x00SP1-sealed\xff", last4="WXYZ"
    )
    CredentialDecision.objects.create(change=approved, decision="approve", by=demo_user)
    # Still waiting for a second board member: not kept (proposed again).
    waiting = CredentialChange.objects.create(
        service="smtp2go", requested_by=admin, approvals_needed=1, wait_hours=24
    )
    CredentialValue.objects.create(
        change=waiting, name="SMTP2GO_API_KEY", ciphertext=b"\x00SP1-waiting", last4="QRST"
    )
    Tester.objects.create(email="tester.one@portal-test.invalid", label="Tester one")
    FeatureSetting.objects.create(key="reservations", enabled=False)
    FeatureSetting.objects.create(key="bank_feeds", enabled=True)
    services.set_rule(key="late_fee.cents", value="900", citation="Declaration §6.3", actor=SYSTEM)
    services.update_letter_settings(letterhead="Kept Letterhead HOA", actor=SYSTEM)
    LetterTemplate.objects.create(kind="statement", subject="Kept subject", body="Kept {body}")
    paper = PaperMailSettings.get()
    paper.address_left_in = "1.25"
    paper.save()
    schedule = BackupSchedule.get()
    schedule.local_daily = 11
    schedule.save()
    security_level.set_initial(security_level.LOW)
    setup_mode.start(reason="fresh install")
    with system_access("test"):
        person = Person.objects.get(user=admin)
    ContactProfile.objects.create(person=person, weekly_digest=True, board_email_mode="daily")
    PushSubscription.objects.create(
        user=admin, endpoint="https://push.example.com/kept", p256dh="k", auth="a"
    )
    PushSubscription.objects.create(
        user=demo_user, endpoint="https://push.example.com/demo", p256dh="k", auth="a"
    )
    # Community data: never exported.
    Lot.objects.create(number=7, street_address="7 Fictional Lane")
    return {
        "admin": admin,
        "demo": demo_user,
        "change": change,
        "approved": approved,
        "waiting": waiting,
    }


def _sealed():
    return {
        (v.change_id, v.name): bytes(v.ciphertext) for v in CredentialValue.objects.order_by("pk")
    }


def test_export_holds_configuration_only_and_never_community_data(world):
    data = keep_config.export_data()
    labels = {t["model"] for t in data["tables"]}
    assert labels == {label for label, _ in keep_config.CONFIG_MODELS}
    text = keep_config.dumps(data)
    for data_word in (
        "community.lot",
        "community.person",
        "7 Fictional Lane",
        "ledger.ledgerentry",
    ):
        assert data_word not in text
    # The demo persona's push subscription stays behind; the kept login's comes along.
    assert "push.example.com/kept" in text and "push.example.com/demo" not in text
    # The key is copied as stored: sealed, never the typed value.
    assert STRIPE_KEY not in text
    assert data["former_logins"] == [world["demo"].pk]


def test_round_trip_keeps_keys_byte_identical_and_settings(world):
    before = {k: v for k, v in _sealed().items() if k[0] != world["waiting"].pk}
    pin = credentials.pin("stripe")
    assert pin == ACCOUNT
    level, mode = security_level.current(), setup_mode.on()
    data = json.loads(keep_config.dumps(keep_config.export_data()))
    config = [label for label, _ in keep_config.CONFIG_MODELS]
    _wipe(config, users=[world["demo"].pk])
    assert not CredentialValue.objects.exists() and not Tester.objects.unscoped("test").exists()
    credentials.forget()

    result = keep_config.import_data(data)

    assert _sealed() == before  # same change ids, same bytes
    credentials.forget()
    assert credentials.pin("stripe") == ACCOUNT
    assert credentials.is_set("STRIPE_SECRET_KEY")
    assert credentials.overview(credentials.BY_KEY["stripe"]) is not None
    assert Tester.objects.unscoped("test").get().email == "tester.one@portal-test.invalid"
    assert dict(FeatureSetting.objects.values_list("key", "enabled")) == {
        "reservations": False,
        "bank_feeds": True,
    }
    rule = GoverningRule.objects.get(key="late_fee.cents")
    # Its history starts at its last change, not at the first one made here (#468 SIR-5405).
    kept = rule.history.order_by("-history_id").first()
    assert kept.value == rule.value and kept.history_date == rule.updated_at
    assert (rule.value, rule.citation) == ("900", "Declaration §6.3")
    assert CommunityProfile.get().letterhead == "Kept Letterhead HOA"
    assert LetterTemplate.objects.get(kind="statement").body == "Kept {body}"
    assert str(PaperMailSettings.get().address_left_in) == "1.25"
    assert BackupSchedule.get().local_daily == 11
    assert security_level.current() == level == security_level.LOW
    assert setup_mode.on() is mode is True
    assert PushSubscription.objects.unscoped("test").get().user_id == world["admin"].pk
    # The demo persona's approval still names the same login: a former login.
    former = User.objects.get(pk=world["demo"].pk)
    assert not former.is_active and not former.has_usable_password()
    assert former.email.endswith("@reseed.invalid")
    assert CredentialDecision.objects.get(change=world["approved"]).by_id == former.pk
    # The change still waiting is not kept: the new board sees it proposed again.
    assert not CredentialChange.objects.filter(pk=world["waiting"].pk).exists()
    assert result["waiting_key_changes"] == 1
    assert former not in keep_logins.kept_users()  # never kept as a login
    # New rows continue after the kept ids.
    assert CredentialChange.objects.create(service="ai").pk > world["approved"].pk
    assert User.objects.create_user("next@portal-test.invalid").pk > former.pk
    assert "keys_and_connections" in result["groups"] and "testers" in result["groups"]


def test_import_records_one_audit_event_with_group_names_and_no_values(world):
    data = json.loads(keep_config.dumps(keep_config.export_data()))
    _wipe([label for label, _ in keep_config.CONFIG_MODELS], users=[world["demo"].pk])
    keep_config.import_data(data)
    event = AuditEvent.objects.get(action="system.config_kept")
    assert set(event.metadata) == {
        "groups",
        "rows",
        "former_logins",
        "waiting_key_changes",
        "waiting_actions",
    }
    assert event.metadata["waiting_key_changes"] == 1
    assert "keys_and_connections" in event.metadata["groups"]
    assert event.metadata["former_logins"] == 1
    text = json.dumps(event.metadata)
    for value in (STRIPE_KEY, "WXYZ", "QRST", ACCOUNT, "tester.one", "Kept Letterhead", "900"):
        assert value not in text


def test_kept_logins_get_their_notification_choices_back(world):
    data = json.loads(keep_config.dumps(keep_config.export_data()))
    _wipe(["community.ContactProfile"])
    _wipe([label for label, _ in keep_config.CONFIG_MODELS], users=[world["demo"].pk])
    keep_config.import_data(data)
    with system_access("test"):
        profile = ContactProfile.objects.get(person__user=world["admin"])
    assert profile.weekly_digest is True and profile.board_email_mode == "daily"


def test_only_delayed_actions_that_took_effect_are_kept(world):
    from core.models import DelayedActionEvent

    DelayedAction.objects.create(kind="records.disposal", summary="data", delay_hours=168)
    done = DelayedAction.objects.create(kind="security.lower", summary="done", delay_hours=168)
    DelayedActionEvent.objects.create(action=done, kind="applied")
    DelayedAction.objects.create(kind="board.permissions", summary="open", delay_hours=0)
    data = keep_config.export_data()
    table = next(t for t in data["tables"] if t["model"] == "core.DelayedAction")
    assert [r["fields"]["summary"] for r in table["rows"]] == ["done"]
    assert data["not_kept"] == {"waiting_key_changes": 1, "waiting_actions": 1}


# --- Refusals ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"format": 2},
        {"kind": "keep_logins"},
        {"schema": "0000000000000000"},
    ],
)
def test_import_refuses_another_format_or_other_code(world, change):
    data = json.loads(keep_config.dumps(keep_config.export_data())) | change
    with pytest.raises(keep_config.KeepConfigError):
        keep_config.import_data(data)


def test_import_refuses_a_table_that_is_not_configuration(world):
    data = json.loads(keep_config.dumps(keep_config.export_data()))
    data["tables"].append({"model": "community.Lot", "group": "x", "rows": []})
    with pytest.raises(keep_config.KeepConfigError, match="not configuration"):
        keep_config.import_data(data)


def test_import_refuses_on_top_of_kept_append_only_records(world):
    """Not emptied first: nothing is duplicated."""
    data = json.loads(keep_config.dumps(keep_config.export_data()))
    data["former_logins"] = []
    with pytest.raises(keep_config.KeepConfigError, match="already"):
        keep_config.import_data(data)


def test_only_on_a_demo_deployment(world, settings):
    settings.SEED_DEMO_ALLOWED = False
    with pytest.raises(keep_config.KeepConfigError, match="SEED_DEMO_ALLOWED"):
        keep_config.export_data()


def test_command_round_trip_prints_no_values(world, tmp_path):
    kept = tmp_path / "config.json"
    out = io.StringIO()
    call_command("keep_config", "export", "--out", str(kept), stdout=out)
    assert out.getvalue() == ""  # the values only ever go to the file
    _wipe([label for label, _ in keep_config.CONFIG_MODELS], users=[world["demo"].pk])
    out = io.StringIO()
    call_command("keep_config", "import", "--in", str(kept), stdout=out)
    line = out.getvalue()
    assert line.startswith("Kept the configuration (keys and connections")
    for value in (STRIPE_KEY, "WXYZ", ACCOUNT, "tester.one", "900"):
        assert value not in line
    kept.write_text("{nope")
    with pytest.raises(CommandError, match="not valid JSON"):
        call_command("keep_config", "import", "--in", str(kept), stdout=io.StringIO())


def test_the_monthly_assessment_goes_with_the_books_activity(world):
    services.set_rule(key="dues.monthly_cents", value="4700", citation="Budget 2026", actor=SYSTEM)
    data = keep_config.export_data()
    table = next(t for t in data["tables"] if t["model"] == "community.GoverningRule")
    keys = {r["fields"]["key"] for r in table["rows"]}
    assert "late_fee.cents" in keys and "dues.monthly_cents" not in keys


# --- The books' structure (owner 2026-12-02: "the reseed appears to have wiped out the GL
# structure") ------------------------------------------------------------------------------


BOOKS = [label for label, group in keep_config.CONFIG_MODELS if group == "books_structure"]


@pytest.fixture
def books(world):
    from ledger import chart
    from ledger.bankfeeds.models import FeedConnection
    from ledger.books import funds
    from ledger.books.models import CodingRule, GLCategory, ReportingBasisChange
    from ledger.models import AccountingSetup, BankConnection
    from operations.models import ExpenseCategory

    admin = world["admin"]
    feed = FeedConnection.objects.create(
        name="SimpleFIN (test bridge)", provider="simplefin", credential="simplefin"
    )
    checking = BankConnection.objects.create(
        provider="simplefin",
        feed=feed,
        display_name="Operating checking",
        account_last_four="0101",
        external_account_id="TEST-ACT-1",
        created_by=admin,
    )
    funds.save_account(
        checking,
        fund="reserve",
        gl_account="1015 Reserve money market",
        opening_balance_cents=1234500,
        actor=SYSTEM,
    )
    category = GLCategory.objects.create(
        key="snow_removal", name="Snow removal", account="6420 Snow removal", kind="expense"
    )
    CodingRule.objects.create(
        name="Plow Co", contains="PLOW CO", category=category, connection=checking
    )
    ExpenseCategory.objects.create(code="6430", name="Pond care")
    setup = AccountingSetup.get()
    setup.opening_cash_on = setup.updated_at.date()
    setup.opening_cash_cents = 999
    setup.save()
    account = chart.claim("1990 Board's own suspense", kind="asset")
    ReportingBasisChange.objects.create(
        fiscal_year=2027, basis="accrual", citation="Board resolution 2026-11", proposed_by=admin
    )
    return {"connection": checking, "category": category, "account": account}


def _chart():
    from ledger.models_chart import ChartAccount

    return sorted(ChartAccount.objects.values_list("pk", "number", "name", "kind", "fund"))


def test_books_structure_round_trip_keeps_accounts_funds_and_rules(world, books):
    from ledger.bankfeeds.models import FeedConnection
    from ledger.books.models import BankAccountSetup, CodingRule, ReportingBasisChange
    from ledger.models import AccountingSetup, BankConnection
    from operations.models import ExpenseCategory

    chart_before = _chart()
    gl_before = AccountingSetup.get().gl_accounts
    data = json.loads(keep_config.dumps(keep_config.export_data()))
    _wipe(
        [label for label, _ in keep_config.CONFIG_MODELS] + ["ledger.OpeningBalance"],
        users=[world["demo"].pk],
    )
    keep_config.import_data(data)

    assert _chart() == chart_before  # same ids, numbers, names, kinds and funds
    assert any(row[1] == "1990" for row in chart_before)
    connection = BankConnection.objects.get(pk=books["connection"].pk)
    # The kept bank-feed key reads nothing into the new data: the account is a
    # statement-file account until a board member links it again.
    assert FeedConnection.objects.filter(credential="simplefin", demo=False).exists()
    assert (connection.feed, connection.provider, connection.external_account_id) == (
        None,
        "file",
        "",
    )
    setup = BankAccountSetup.objects.get(connection=connection)
    assert (setup.fund, setup.gl_account) == ("reserve", "1015 Reserve money market")
    rule = CodingRule.objects.get()
    assert (rule.category_id, rule.connection_id) == (books["category"].pk, connection.pk)
    assert ExpenseCategory.objects.filter(code="6430", name="Pond care").exists()
    assert ReportingBasisChange.objects.get().basis == "accrual"
    # Activity goes with the old data: opening balances and the books' start.
    assert setup.opening_balance_cents is None
    accounting = AccountingSetup.get()
    assert accounting.gl_accounts == gl_before
    assert (accounting.opening_cash_cents, accounting.opening_cash_on) == (0, None)
    event = AuditEvent.objects.get(action="system.config_kept")
    assert "books_structure" in event.metadata["groups"]


def test_books_activity_is_never_exported(world, books):
    data = keep_config.export_data()
    labels = {t["model"] for t in data["tables"]}
    for activity in (
        "ledger.LedgerEntry",
        "ledger.JournalEntry",
        "ledger.BankTransaction",
        "ledger.OpeningBalance",
        "ledger.PeriodClose",
        "ledger.Budget",
        "ledger.BankReconciliation",
    ):
        assert activity not in labels
        assert keep_config.classification(apps.get_model(activity)) == "reset"
    text = keep_config.dumps(data)
    assert "1234500" not in text  # the old opening balance
    assert set(BOOKS) <= labels


def test_demo_bank_connections_and_rules_are_never_kept(world, books):
    from ledger.bankfeeds.models import FeedConnection
    from ledger.books.models import CodingRule
    from ledger.models import BankConnection

    demo_feed = FeedConnection.objects.create(
        name="SimpleFIN (demo)", provider="simplefin", credential="demo", demo=True
    )
    BankConnection.objects.create(
        provider="simplefin",
        feed=demo_feed,
        display_name="Operating checking (demo)",
        external_account_id="DEMO-ACT-operating",
        created_by=world["admin"],
    )
    BankConnection.objects.create(
        provider="file", display_name="Reserve savings (demo)", created_by=world["admin"]
    )
    CodingRule.objects.create(
        name="Interest (demo)", contains="INTEREST", category=books["category"]
    )
    data = keep_config.export_data()
    rows = {t["model"]: t["rows"] for t in data["tables"]}
    assert [r["pk"] for r in rows["ledger.FeedConnection"]] != [] and demo_feed.pk not in {
        r["pk"] for r in rows["ledger.FeedConnection"]
    }
    names = [r["fields"]["display_name"] for r in rows["ledger.BankConnection"]]
    assert names == ["Operating checking"]
    assert [r["fields"]["name"] for r in rows["ledger.CodingRule"]] == ["Plow Co"]


def test_a_demo_connection_never_calls_the_bank(world, monkeypatch):
    from ledger.bankfeeds import feed, simplefin, stripe_fa
    from ledger.bankfeeds.base import BankFeedError
    from ledger.bankfeeds.models import FeedConnection
    from ledger.models import BankConnection

    calls = []
    monkeypatch.setattr(simplefin, "fetch", lambda *a, **k: calls.append("simplefin"))
    monkeypatch.setattr(stripe_fa, "fetch", lambda *a, **k: calls.append("stripe_fa"))
    # A real SimpleFIN key is saved (kept by the reseed): the demo never uses it.
    monkeypatch.setattr(feed, "access_url", lambda source=None: "https://user:pw@bridge.invalid/x")
    demo_feed = FeedConnection.objects.create(
        name="SimpleFIN (demo)", provider="simplefin", credential="demo", demo=True
    )
    conn = BankConnection.objects.create(
        provider="simplefin",
        feed=demo_feed,
        display_name="Operating checking (demo)",
        external_account_id="DEMO-ACT-operating",
        created_by=world["admin"],
    )
    for call in (
        lambda: feed.sync(conn, actor=SYSTEM),
        lambda: feed.sync(source=demo_feed, actor=SYSTEM),
        lambda: feed.refresh_accounts(demo_feed, actor=SYSTEM),
        lambda: feed._fetch(demo_feed, "https://user:pw@bridge.invalid/x"),
    ):
        with pytest.raises(BankFeedError, match="demo connection"):
            call()
    monkeypatch.setattr(
        feed, "_services", lambda: type("S", (), {"feature_on": staticmethod(lambda: True)})
    )
    assert feed.sync_all() == 0
    assert calls == []


def test_a_tester_added_from_people_is_kept_without_the_person(world):
    """0.65.0 integration: a tester the board added from People (0.63.0) names a
    Person, who is community data and reset; the row comes back without the link."""
    with system_access("test"):
        person = Person.objects.get(user=world["admin"])
    Tester.objects.create(email="from.people@portal-test.invalid", from_people=True, person=person)
    data = json.loads(keep_config.dumps(keep_config.export_data()))
    rows = next(t["rows"] for t in data["tables"] if t["model"] == "comms.Tester")
    assert {r["fields"]["email"] for r in rows} == {
        "tester.one@portal-test.invalid",
        "from.people@portal-test.invalid",
    }
    assert all(r["fields"]["person"] is None for r in rows)
    _wipe([label for label, _ in keep_config.CONFIG_MODELS], users=[world["demo"].pk])
    keep_config.import_data(data)
    kept = Tester.objects.unscoped("test").get(email="from.people@portal-test.invalid")
    assert kept.from_people and kept.person_id is None


def test_import_after_migrations_reseeded_the_volunteer_terms(world):
    """A reseed migrates first (operations 0028 seeds terms version 1), then imports."""
    from operations.volunteering_models import VolunteerTerms

    with system_access("test"):
        seed = VolunteerTerms.objects.order_by("version").first()
        values = {f.attname: getattr(seed, f.attname) for f in VolunteerTerms._meta.concrete_fields}
    data = json.loads(keep_config.dumps(keep_config.export_data()))
    config = [label for label, _ in keep_config.CONFIG_MODELS]
    _wipe(config, users=[world["demo"].pk])
    with system_access("test"):
        VolunteerTerms.objects.create(**values)  # what the migration does on a new database
    keep_config.import_data(data)
    with system_access("test"):
        assert list(VolunteerTerms.objects.values_list("version", flat=True)) == [1]
