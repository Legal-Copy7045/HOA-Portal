"""The accelerated simulation's tooling (D102): the cron reader, the stage's
checks from a results file, the run.py options, and a one-month smoke run.

The smoke run is a subprocess on a database of its own (``SIM_SMOKE_DB``,
default ``hoa_sim_smoke``, on the server in DATABASE_URL): the simulation sets
Django up itself, on its own settings, with its clock moved by time-machine.
"""

from __future__ import annotations

import datetime
import json
import os
import subprocess  # nosec B404 - the simulation's own script
import sys
from pathlib import Path

import pytest

from regression import run
from regression.simulation.clock import Cron

ROOT = Path(__file__).resolve().parents[2]


def test_cron_fields_and_days():
    c = Cron("23 5 1 * *")
    assert c.runs_on(datetime.date(2026, 3, 1)) and not c.runs_on(datetime.date(2026, 3, 2))
    assert [t.strftime("%H:%M") for t in c.fire_times(datetime.date(2026, 3, 1))] == ["05:23"]
    monday = Cron("13 7 * * 1")
    assert monday.runs_on(datetime.date(2026, 11, 30)) and not monday.runs_on(
        datetime.date(2026, 11, 29)
    )
    every5 = Cron("2-59/5 * * * *")
    assert every5.per_day() == 288
    assert len(every5.fire_times(datetime.date(2026, 1, 1), max_per_day=24)) == 24
    assert Cron("7,27,47 * * * *").minutes == [7, 27, 47]
    assert Cron("41 */4 * * *").hours == [0, 4, 8, 12, 16, 20]


def test_every_periodic_task_has_a_cron_the_simulation_reads():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings.test")
    from regression.simulation import tasks

    names = {p.name for p in tasks.periodic_tasks()}
    assert "ledger.tasks.books_auto_close" in names and "ledger.tasks.late_fees" in names
    assert "core.tasks.remove_old_jobs" not in names  # Procrastinate's own housekeeping
    for p in tasks.periodic_tasks():
        assert p.cron.per_day() >= 1


def test_jobs_that_fire_all_day_are_thinned_the_daily_ones_never():
    """35 jobs that fire every hour or oftener were 840 of a simulated day's 940 runs, and the
    weekly simulation ran out of time in month 8 of 18 (2026-12-27)."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings.test")
    from regression.simulation import engine, tasks

    limit = engine.Options().max_per_day
    assert limit == engine.RUNS_PER_DAY == 8
    day = datetime.date(2026, 1, 14)
    every = tasks.periodic_tasks()
    ran = {p.name for _at, p in tasks.schedule_for(day, every, max_per_day=limit)}
    assert ran == {p.name for p in every if p.cron.fire_times(day)}  # each still runs
    hourly = Cron("13 * * * *").fire_times(day, max_per_day=limit)
    assert [t.hour for t in hourly] == [0, 3, 6, 9, 12, 15, 18, 21]
    assert len(Cron("20 9-16 * * *").fire_times(day, max_per_day=limit)) == 8


def _data(**over):
    data = {
        "options": {"start": "2025-06-01", "months": 2},
        "stopped": "",
        "simulated_through": "2025-07-31",
        "invariants": {"books.trial_balance": 61, "close.month_closed": 61},
        "failures": [
            {
                "date": "2025-07-04",
                "invariant": "close.month_closed",
                "event": "(end of day)",
                "problem": "x",
            }
        ],
        "timeline": [
            {"month": "2025-06", "events": {"payment.check": 3, "deposit.made (nothing to do)": 1}}
        ],
        "errors": [{"date": "2025-06-09", "event": "arc.request", "detail": "TypeError: y\ntrace"}],
        "job_failures": [],
        "probes": [
            {
                "event": "probe.manager_approves_invoice",
                "status": "pass",
                "detail": "PermissionDenied",
            }
        ],
        "snapshots": [
            {
                "month": 6,
                "ok": True,
                "detail": "",
                "path": "regression/out/simulation/month-06.dump",
            }
        ],
        "year_end": {"years": {"2025": {"year_closed": True, "package_files": 12}}},
    }
    data.update(over)
    return data


def test_the_stage_checks_from_a_results_file():
    rows = {key: (status, detail) for key, status, detail, _e in run.simulation_checks(_data())}
    assert rows["invariant: books.trial_balance"][0] == "pass"
    assert rows["invariant: close.month_closed"] == ("fail", "2025-07-04 after (end of day): x")
    assert rows["event: payment.check"][0] == "pass"
    assert rows["event: deposit.made"][0] == "pass"  # "(nothing to do)" is the same kind
    assert rows["event: arc.request"] == ("fail", "2025-06-09: TypeError: y")
    assert rows["probe refused: probe.manager_approves_invoice"][0] == "pass"
    assert rows["snapshot month 6"][0] == "pass"
    assert rows["year-end package, fiscal year 1 of the run"][0] == "pass"
    assert rows["no background job failed"][0] == "pass"


def test_the_adversarial_attempts_become_checks():
    rows = [
        {
            "date": "2025-06-20",
            "attempt": "an owner approves an invoice",
            "role": "owner",
            "expect": "refused",
            "status": "pass",
            "detail": "refused: PermissionDenied",
        },
        {
            "date": "2025-07-20",
            "attempt": "an owner approves an invoice",
            "role": "owner",
            "expect": "refused",
            "status": "fail",
            "detail": "went through unnoticed: x",
        },
        {
            "date": "2025-06-20",
            "attempt": "edit a vote's ballot",
            "role": "board member",
            "expect": "refused",
            "status": "skip",
            "detail": "nothing to try it on",
        },
        {
            "date": "2025-06-20",
            "attempt": "split invoices",
            "role": "manager",
            "expect": "detected",
            "status": "pass",
            "detail": "detected: Possible duplicate",
        },
    ]
    checks = {k: (st, d) for k, st, d, _e in run.adversarial_checks({"adversarial": rows})}
    assert checks["adversarial: an owner approves an invoice"][0] == "fail"
    assert "2025-07-20 as owner" in checks["adversarial: an owner approves an invoice"][1]
    assert checks["adversarial: edit a vote's ballot"][0] == "skip"
    assert checks["adversarial: split invoices"][0] == "pass"
    keys = [k for k, *_ in run.simulation_checks(_data(adversarial=rows))]
    assert "adversarial: split invoices" in keys
    assert run.adversarial_checks({}) == []  # an older results file


def test_the_adversarial_pack_names_each_attempt_once_and_runs_twice_in_a_long_run():
    _django()
    from regression.simulation.engine import Options
    from regression.simulation.scenario import adversarial

    names = [a.name for a in adversarial.ATTEMPTS]
    assert len(names) == len(set(names)) and len(names) >= 90
    assert {a.expect for a in adversarial.ATTEMPTS} == {"refused", "recorded", "detected"}
    roles = {a.role for a in adversarial.ATTEMPTS}
    for role in (
        "owner",
        "board member",
        "treasurer",
        "manager",
        "auditor",
        "sysadmin",
        "former owner",
        "tenant",
        "database (hoa_app)",
    ):
        assert role in roles, role

    class Sc:
        o = Options(months=1, start=datetime.date(2026, 3, 1))

    assert adversarial.battery_days(Sc) == [datetime.date(2026, 3, 20)]
    Sc.o = Options(months=18, start=datetime.date(2025, 6, 1))
    assert adversarial.battery_days(Sc) == [datetime.date(2025, 6, 20), datetime.date(2026, 11, 20)]


def test_simulation_is_never_a_default_stage_nor_in_check():
    assert "simulation" not in run.DEFAULT_STAGES
    assert run.chosen_stages([]) == ["ci", "unit", "scenarios", "page", "manual"]
    assert run.chosen_stages(["--stage", "simulation", "--months", "3", "--fast"]) == ["simulation"]
    assert run.OPTIONS["months"] == 3 and run.OPTIONS["fast"]
    run.chosen_stages([])


def test_the_workflow_is_manual_only():
    import yaml

    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "simulation.yml").read_text())
    triggers = wf.get("on") or wf.get(True)
    assert set(triggers) == {"workflow_dispatch"}
    job = wf["jobs"]["simulate"]
    assert job["timeout-minutes"] <= 350 and wf["permissions"] == {"contents": "read"}
    text = (ROOT / ".github" / "workflows" / "simulation.yml").read_text()
    assert "retention-days: 3" in text and "${{ inputs" not in text.split("run: |", 1)[1]


def _smoke_url() -> str:
    base = os.environ.get("DATABASE_URL", "postgres://hoa_owner:hoa_owner@localhost:5432/hoa")
    return base.rsplit("/", 1)[0]


@pytest.mark.skipif(os.environ.get("SIM_SMOKE", "1") == "0", reason="SIM_SMOKE=0")
def test_a_one_month_smoke_run_keeps_every_invariant(tmp_path):
    out = tmp_path / "simulation.json"
    env = {
        **os.environ,
        "SIM_DATABASE_BASE": _smoke_url(),
        "PYTHONPATH": str(ROOT),
    }
    env.pop("DJANGO_SETTINGS_MODULE", None)
    proc = subprocess.run(  # nosec B603
        [
            sys.executable,
            str(ROOT / "regression" / "simulation" / "sim.py"),
            "--smoke",
            "--db",
            os.environ.get("SIM_SMOKE_DB", "hoa_sim_smoke"),
            "--out",
            str(out),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.exists(), proc.stdout[-2000:] + proc.stderr[-2000:]
    data = json.loads(out.read_text())
    assert not data["stopped"], data["failures"][:3]
    assert not data["failures"], data["failures"][:3]
    assert not data["errors"], [e["detail"][:400] for e in data["errors"][:3]]
    assert data["invariants"]["ledger.home_accounts"] >= 28
    events = data["timeline"][0]["events"]
    assert events.get("payment.check", 0) > 5 and events.get("setup.bank_and_books") == 1
    # The adversarial finance pack ran on day 20 and nothing went through unnoticed.
    tried = data["adversarial"]
    assert len(tried) >= 90, len(tried)
    holes = [f"{r['attempt']}: {r['detail'][:200]}" for r in tried if r["status"] == "fail"]
    assert not holes, holes


# --- Review fixes, 0.47.0 (regression/catalogue/fixes_047.yaml) ------------------------------


def _django():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings.test")
    import django

    django.setup()


def test_every_append_only_table_is_watched_whatever_its_key():
    """BUG-001: the UUID-keyed secret-ballot and survey tables are watched too."""
    _django()
    from django.apps import apps

    from core.append_only import AppendOnlyModel
    from regression.simulation import invariants

    watched = {t: integer for t, _pk, integer in invariants.AppendOnlyWatch().tables}
    for model in apps.get_models():
        if issubclass(model, AppendOnlyModel) and not model._meta.proxy:
            assert model._meta.db_table in watched, model._meta.label
    for table in (
        "governance_secretchoice",
        "governance_electionchoice",
        "governance_surveyresponse",
        "governance_surveyanswer",
    ):
        assert watched[table] is False, table


def test_a_changed_or_deleted_uuid_row_is_a_break(monkeypatch):
    _django()
    import collections

    from regression.simulation import invariants

    watch = invariants.AppendOnlyWatch()
    watch.tables = [("governance_secretchoice", "id", False)]
    states = iter(
        [
            {"a": 1, "b": 1},
            {"a": 1, "b": 1, "c": 1},  # a row added: fine
            {"a": 1, "x": 1, "c": 1},  # b changed
            {"a": 1, "x": 1},  # c deleted
        ]
    )
    monkeypatch.setattr(watch, "_row_hashes", lambda table: collections.Counter(next(states)))
    assert watch.check() == []
    assert watch.check() == []
    assert watch.check() == ["governance_secretchoice: 1 row(s) changed"]
    assert watch.check() == ["governance_secretchoice: 1 row(s) deleted"]


@pytest.mark.django_db
def test_the_append_only_watch_reads_every_table_on_the_database():
    from regression.simulation import invariants

    watch = invariants.AppendOnlyWatch()
    assert watch.check() == [] and watch.check() == []
    assert "governance_secretchoice" in watch.rows


@pytest.mark.django_db
def test_statement_emails_are_checked_account_by_account():
    """BUG-002: one account sent is not enough; every emailable account must be."""
    from django.utils import timezone

    from community import services as community
    from community.models import Account
    from community.tests.factories import LotFactory, make_member
    from core.policy import SYSTEM
    from core.scoping import system_access
    from ledger import services
    from ledger.models import StatementEmail
    from regression.simulation import invariants

    today = timezone.localdate()
    community.set_rule(key="dues.monthly_cents", value="4500", citation="Decl 6", actor=SYSTEM)
    from community.models import ContactProfile, Person

    lots = [LotFactory() for _ in range(3)]
    for lot in lots:
        user = make_member(lots=[lot])
        # 0.88.0: only the email choice brings the statement email (D183 addendum).
        with system_access("test"):
            ContactProfile.objects.update_or_create(
                person=Person.objects.get(user=user),
                defaults={"electronic_notice_consent": True, "consent_changed_at": timezone.now()},
            )
    services.post_monthly_assessments(year=today.year, month=today.month, actor=SYSTEM)
    with system_access("test"):
        accounts = [Account.objects.get(lot=lot, closed_on__isnull=True) for lot in lots]
    day3 = today.replace(day=3)
    period = f"{today:%Y-%m}"

    def check():
        return invariants._guard("reminders.statement_emails", invariants.statements_sent, day3)

    result = check()
    assert len(result.problems) == 1 and "3 account(s)" in result.problems[0]
    with system_access("test"):
        StatementEmail.objects.create(account=accounts[0], period=period, recipients=1)
    result = check()
    assert "2 account(s)" in result.problems[0]
    assert f"#{accounts[0].pk}," not in result.problems[0] + ","
    assert f"#{accounts[1].pk}" in result.problems[0]
    with system_access("test"):
        for account in accounts[1:]:
            StatementEmail.objects.create(account=account, period=period, recipients=1)
    assert check().ok


def test_sim_refuses_to_drop_a_database_that_is_not_a_simulation_one(monkeypatch):
    """BUG-003 / EXP-004: never the development, regression or any other database."""
    from regression.simulation import sim

    env = {"DATABASE_URL": "postgres://u:p@localhost:5432/hoa_dev", "HOA_DB_NAME": "hoa_x_sim"}
    for name in ("hoa", "postgres", "hoa_dev", "hoa_x_sim", "other_sim", "HOA_SIM", "hoa-sim", ""):
        assert sim.database_problem(name, env), name
    for name in ("hoa_sim", "hoa_sim_smoke", "hoa_bfix47_sim", "hoa_bsim_six"):
        assert sim.database_problem(name, env) == "", name

    def boom(*a, **kw):
        raise AssertionError("must not connect")

    monkeypatch.setattr(sim, "fresh_database", boom)
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@localhost:5432/hoa_sim_mine")
    assert sim.main(["--db", "hoa"]) == 2
    assert sim.main(["--db", "hoa_owner_data"]) == 2
    assert sim.main(["--db", "hoa_sim_mine"]) == 2  # the portal's own database


def test_sim_months_and_seed_are_range_checked():
    """EXP-003 / BUG-006: 1 to 24 months, a seed of at most 9 digits."""
    from regression.simulation import sim

    assert sim.parse(["--months", "1"]).months == 1
    assert sim.parse(["--months", "24", "--seed", "123456789"]).months == 24
    for bad in (
        ["--months", "0"],
        ["--months", "25"],
        ["--months", chr(0xB2)],
        ["--seed", "1" * 10],
    ):
        with pytest.raises(SystemExit):
            sim.parse(bad)
    for bad in ("0", "25", "-1", "x"):
        with pytest.raises(SystemExit):
            run.chosen_stages(["--stage", "simulation", "--months", bad])
    assert run.sim_months("18") == 18
    run.chosen_stages([])


def test_the_workflow_checks_the_months_range_and_pins_postgres():
    """EXP-003 and SEC-001: the step refuses months outside 1-24; every
    workflow Postgres service is the docker-compose.yml image, by digest."""
    import re

    text = (ROOT / ".github" / "workflows" / "simulation.yml").read_text()
    assert '"$SIM_MONTHS" -gt 24' in text and '"$SIM_MONTHS" -lt 1' in text
    assert '"${#SIM_SEED}" -gt 9' in text
    compose = (ROOT / "docker-compose.yml").read_text()
    pinned = re.search(r"image: (postgres:\S+@sha256:[0-9a-f]{64})", compose).group(1)
    for wf in ("ci.yml", "simulation.yml"):
        # A service's image, or the pin a step starts or picks through the mirror (D-MIRROR).
        found = re.findall(
            r"(?:image|PG_IMAGE): (postgres:\S+)", (ROOT / ".github/workflows" / wf).read_text()
        )
        assert found and all(i == pinned for i in found), (wf, found)


def test_the_network_guard_refuses_and_records_outside_hosts():
    """EXP-001: an unfaked outside call fails loudly and is counted."""
    import socket

    from regression.simulation import netguard

    guard = netguard.Guard({"db.internal"})
    real = socket.getaddrinfo
    guard.install()
    try:
        with pytest.raises(netguard.OutboundBlocked):
            socket.getaddrinfo("fake-clamd", 3310)
        with pytest.raises(netguard.OutboundBlocked):
            socket.create_connection(("93.184.215.14", 443), timeout=1)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            with pytest.raises(netguard.OutboundBlocked):
                sock.connect(("93.184.215.14", 443))
        finally:
            sock.close()
        assert guard.allows("localhost") and guard.allows("127.0.0.1") and guard.allows("::1")
        assert guard.allows("db.internal") and not guard.allows("smtp.example.org")
        socket.getaddrinfo("localhost", 5432)  # the database is reachable
    finally:
        guard.uninstall()
    assert socket.getaddrinfo is real
    assert guard.blocked == {"fake-clamd:3310": 1, "93.184.215.14:443": 2}


def test_the_network_guard_sees_a_call_that_a_proxy_would_hide(monkeypatch):
    """A proxy on this machine is loopback, which the guard allows: while the guard is
    on, an outside call goes straight out and is refused (the full check of 2026-12-28)."""
    import os
    import urllib.request

    from regression.simulation import netguard

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:9")
    guard = netguard.Guard()
    guard.install()
    try:
        with pytest.raises(netguard.OutboundBlocked):
            urllib.request.build_opener().open("https://service.example.org/", timeout=1)
    finally:
        guard.uninstall()
    assert guard.blocked == {"service.example.org:443": 1}
    assert os.environ["HTTPS_PROXY"] == os.environ["https_proxy"] == "http://127.0.0.1:9"


@pytest.mark.django_db
def test_the_fakes_answer_amazons_bill(monkeypatch):
    """The weekly read of the services' bills works in the simulation, and asks nobody outside."""
    import datetime
    from types import SimpleNamespace

    from comms import ses
    from core import service_bills
    from core.models import ServiceBill
    from regression.simulation.fakes import Fakes

    cfg = SimpleNamespace(configured=True, key_id="AKIASIMFAKE", secret="sim-fake")  # nosec B106
    monkeypatch.setattr(ses, "config", lambda: cfg)
    monkeypatch.setattr(service_bills, "_wanted", lambda service: service == "amazon")
    now = datetime.datetime(2026, 3, 15, 12, tzinfo=datetime.UTC)
    fakes = Fakes()
    real = service_bills.transport
    fakes.install()
    try:
        assert service_bills.read_all(now) == {"amazon": "ok"}
    finally:
        fakes.uninstall()
    assert service_bills.transport is real
    assert fakes.outbound_blocked == {}
    bills = {b.month: (b.amount_micros, b.final) for b in ServiceBill.objects.all()}
    assert len(bills) == service_bills.MONTHS_BACK
    assert bills[datetime.date(2026, 2, 1)] == (420_000, True)
    assert bills[datetime.date(2026, 3, 1)] == (420_000, False)


def test_the_fakes_answer_the_scanner_health_check_without_a_socket(settings):
    """EXP-001: the health check's ClamAV version query is faked; USPS (off)
    answers 503 (EXP-006); the guard is in while the fakes are."""
    _django()
    import socket

    from comms import usps_iv
    from core import health
    from regression.simulation import netguard
    from regression.simulation.fakes import Fakes

    settings.DOCUMENT_SCANNER = "clamd"
    settings.DOCUMENT_CLAMD_ADDRESS = "fake-clamd:3310"
    fakes = Fakes()
    real = health.scanner_version
    fakes.install()
    try:
        assert health._signatures()[0] is True
        assert usps_iv.transport("GET", "https://example.org/", None, {})[0] == 503
        with pytest.raises(netguard.OutboundBlocked):
            socket.getaddrinfo("fake-clamd", 3310)
    finally:
        fakes.uninstall()
    assert health.scanner_version is real
    assert fakes.outbound_blocked == {"fake-clamd:3310": 1}


def test_the_stage_fails_on_an_outside_call_or_a_refused_task_or_kind():
    """EXP-001 and BUG-006 in the stage's checks."""
    data = _data(
        timeline=[
            {
                "month": "2025-06",
                "events": {
                    "payment.check": 6,
                    "payment.check (refused)": 4,
                    "arc.request": 9,
                    "arc.request (refused)": 1,
                },
            }
        ],
        errors=[],
        refusals=[
            *[{"event": "payment.check", "detail": "LedgerError: x"}] * 4,
            {"event": "arc.request", "detail": "ArcError: y"},
            {"event": "task ledger.tasks.late_fees", "detail": "AllocationError: z"},
        ],
        outbound_blocked={"fake-clamd:3310": 2},
    )
    rows = {key: (status, detail) for key, status, detail, _e in run.simulation_checks(data)}
    assert rows["no outbound network call"] == ("fail", "fake-clamd:3310 x2")
    assert rows["refusals: payment.check"][0] == "fail"  # 4 of 10
    assert rows["refusals: arc.request"][0] == "pass"  # 1 of 10
    assert rows["refusals: task ledger.tasks.late_fees"][0] == "fail"
    clean = {k: s for k, s, _d, _e in run.simulation_checks(_data(refusals=[]))}
    assert clean["no outbound network call"] == "pass"


def test_error_rows_keep_frames_not_source_lines():
    """EXP-005: the class, the message and file:line frames only."""
    from regression.simulation.engine import failure_detail

    def inner():
        hidden = "sim0001@example.com"
        raise ValueError("boom" if hidden else "")

    try:
        inner()
    except ValueError as exc:
        text = failure_detail(exc)
    assert text.startswith("ValueError: boom\n")
    assert "regression/tests/test_simulation.py:" in text and "in inner" in text
    assert "hidden" not in text and "sim0001" not in text


# --- Scenario packs (0.54.0, regression/catalogue/simulation_packs_054.yaml) -------------------


def test_scenario_packs_are_chosen_by_name():
    from regression.simulation import sim

    names = sim.pack_names()  # read before Django is set up
    assert names.parse("all") == names.ORDER and names.parse(None) == names.ORDER
    assert names.parse("none") == ()
    assert names.parse("bank_noise, year_end") == ("year_end", "bank_noise")  # run order
    with pytest.raises(ValueError, match="unknown scenario pack"):
        names.parse("year_end,nonsense")
    assert sim.parse(["--scenario", "year_end"]).scenario == ("year_end",)
    with pytest.raises(SystemExit):
        sim.parse(["--scenario", "nonsense"])
    assert run.chosen_stages(["--stage", "simulation", "--scenario", "bank_noise"]) == [
        "simulation"
    ]
    assert run.OPTIONS["scenario"] == "bank_noise"
    run.chosen_stages(["--stage", "simulation", "--scenario", "none"])
    assert run.OPTIONS["scenario"] == "none"
    run.chosen_stages([])


def test_every_pack_module_is_registered_with_its_contract():
    _django()
    from regression.simulation.scenario import packs

    mods = packs.modules()
    assert tuple(mods) == packs.ORDER
    for name, mod in mods.items():
        assert name == mod.NAME and mod.TITLE and mod.SPAN >= 1
        assert callable(mod.plan) and callable(mod.checks)


def test_a_pack_starts_in_its_month_or_earlier_or_is_skipped():
    from regression.simulation.scenario.packs import anchor_for

    assert anchor_for(7, 5, 18) == (7, "")
    assert anchor_for(13, 2, 6) == (4, "")  # moved earlier to fit
    assert anchor_for(7, 5, 5)[0] is None  # does not fit: skipped, with the reason
    assert "needs 6 months" in anchor_for(7, 5, 5)[1]


def test_the_year_end_pack_starts_in_the_runs_first_december():
    _django()
    from regression.simulation.engine import Options
    from regression.simulation.scenario.packs import year_end

    o = Options(months=18, start=datetime.date(2025, 5, 1))
    assert year_end.preferred(o) == 7  # December 2025
    assert year_end.preferred(Options(months=6, start=datetime.date(2025, 8, 1))) == 4
    # December is the run's last month: no January to close it in.
    assert year_end.preferred(Options(months=5, start=datetime.date(2025, 8, 1))) is None
    assert year_end.preferred(Options(months=3, start=datetime.date(2026, 1, 1))) is None


def test_the_stage_reports_each_pack_and_its_month_end_checks():
    data = _data(
        invariants={"books.trial_balance": 61, "pack.bank_noise.dispute_flagged": 0},
        monthly_checks={"pack.bank_noise.dispute_flagged": 2, "money.audited": 2},
        failures=[
            {
                "date": "2025-07-31",
                "invariant": "pack.sale_in_collections.collections_stop_for_buyer",
                "event": "(month end)",
                "problem": "lot 5: 1 collection letter(s) after the sale",
            }
        ],
        packs={
            "bank_noise": {"ran": True, "anchor_month": 1, "events": 9, "reason": ""},
            "year_end": {
                "ran": False,
                "anchor_month": None,
                "events": 0,
                "reason": "the run has no December to close",
            },
        },
    )
    rows = {key: (status, detail) for key, status, detail, _e in run.simulation_checks(data)}
    assert rows["invariant: pack.bank_noise.dispute_flagged"] == ("pass", "held 2 month end(s)")
    assert rows["invariant: money.audited"] == ("pass", "held 2 month end(s)")
    assert rows["invariant: books.trial_balance"] == ("pass", "held 61 day(s)")
    assert rows["invariant: pack.sale_in_collections.collections_stop_for_buyer"][0] == "fail"
    assert rows["scenario pack: bank_noise"] == ("pass", "from month 1, 9 event(s)")
    assert rows["scenario pack: year_end"] == ("skip", "the run has no December to close")


def test_the_simulation_stage_passes_the_scenario_to_sim(monkeypatch, tmp_path):
    seen = {}

    def fake_run(cmd, log, timeout=None):
        seen["cmd"] = cmd
        return 1, "no results"

    monkeypatch.setattr(run, "run", fake_run)
    monkeypatch.setattr(run, "OUT", tmp_path)
    monkeypatch.setitem(run.OPTIONS, "scenario", "year_end,bank_noise")
    monkeypatch.setitem(run.OPTIONS, "months", 3)

    class St:
        rows: list = []

        def add(self, *row):
            self.rows.append(row)

    run.stage_simulation(St())
    i = seen["cmd"].index("--scenario")
    assert seen["cmd"][i + 1] == "year_end,bank_noise"


@pytest.mark.django_db
def test_the_money_audit_watch_flags_a_money_row_without_an_audit_event(monkeypatch):
    from community.tests.factories import LotFactory
    from core.scoping import system_access
    from ledger.models import LedgerEntry
    from regression.simulation import invariants

    # No window: an audit event an earlier test left in this database within two
    # minutes of the row (the shuffled readiness order, 0.103.0) must not hide it.
    monkeypatch.setattr(invariants, "MONEY_AUDIT_SECONDS", 0)
    watch = invariants.MoneyAuditWatch()
    watch.start()
    assert watch.check() == []
    with system_access("test"):
        lot = LotFactory()
        row = LedgerEntry.objects.create(
            lot=lot,
            posted_on=datetime.date(2026, 1, 1),
            kind="other_charge",
            amount_cents=100,
            description="No audit (test)",
        )
    problems = watch.check()
    assert problems and f"#{row.pk}" in problems[0] and "ledger.LedgerEntry" in problems[0]
    assert watch.check() == []  # each row reported once


@pytest.mark.django_db
def test_a_deferred_job_that_asks_for_its_context_runs(monkeypatch):
    """A task that asks which try it is on (``pass_context``) gets what the worker would give it. Without
    it every ARC review email failed in the simulation, and the weekly full check with them."""
    from django.db import connection

    from arc import review_emails
    from regression.simulation import tasks

    sent, failed = [], []
    monkeypatch.setattr(review_emails, "send_started", lambda pk: sent.append(pk) or 1)
    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, args) "
            "VALUES ('email', 'comms.tasks.send_arc_review_email', '{\"request_id\": 7}'::jsonb)"
        )
    tasks.drain(on_failure=lambda name, text: failed.append((name, text)))
    assert (sent, failed) == ([7], [])


@pytest.mark.django_db
def test_job_health_reads_the_queue_on_the_simulated_clock():
    """0.47.0 backlog: Procrastinate dates its events with Postgres's clock,
    which the simulation cannot move. After each drain the simulation puts
    them on its own clock, so a failure ages out of "the last day" and a job
    left "doing" looks hung, on simulated time as on a real server."""
    import time_machine
    from django.db import connection

    from core import job_health
    from regression.simulation import tasks

    day = datetime.datetime(2025, 3, 10, 12, tzinfo=datetime.UTC)

    def job(task, *, finish):
        with connection.cursor() as cur:
            cur.execute(
                "INSERT INTO procrastinate_jobs (queue_name, task_name, args) "
                "VALUES ('default', %s, '{}'::jsonb) RETURNING id",
                [task],
            )
            job_id = cur.fetchone()[0]
            # A live worker runs it (its heartbeat is ahead of every moment looked at).
            cur.execute(
                "INSERT INTO procrastinate_workers (last_heartbeat) VALUES (%s) RETURNING id",
                [day + datetime.timedelta(days=3)],
            )
            cur.execute(
                "UPDATE procrastinate_jobs SET status = 'doing', worker_id = %s WHERE id = %s",
                [cur.fetchone()[0], job_id],
            )
            if finish:
                cur.execute("SELECT procrastinate_finish_job_v1(%s, 'failed', false)", [job_id])

    tasks._stamped["upto"] = 0
    with time_machine.travel(day, tick=False):
        job("payments.tasks.daily_sync", finish=True)
        job("core.tasks.growth_snapshot", finish=False)
        assert tasks.stamp_events() >= 4  # deferred, started (x2), failed
        assert {(p.kind, p.task) for p in job_health.problems()} == {("failed", "daily_sync")}
    with time_machine.travel(day + datetime.timedelta(hours=2), tick=False):
        kinds = {(p.kind, p.task) for p in job_health.problems()}
        assert kinds == {("failed", "daily_sync"), ("stuck", "growth_snapshot")}
    with time_machine.travel(day + datetime.timedelta(days=2), tick=False):
        # Unstamped, the failure would carry today's real date and never age out.
        assert {p.kind for p in job_health.problems()} == {"stuck"}
    with time_machine.travel(day, tick=False):
        assert tasks.stamp_events() == 0  # each event is stamped once


class _Rows:
    def __init__(self):
        self.rows = []

    def add(self, *row):
        self.rows.append(row)


def test_every_simulation_run_crawls_its_last_snapshot(monkeypatch, tmp_path):
    """0.47.0 backlog: the stage crawls its newest snapshot with the page
    stage's crawl, on its own database and port, and reports each check."""
    seen = {}

    def fake_site(st, **kw):
        seen.update(kw)
        return {}, type("P", (), {"pid": 0})()

    def fake_crawl(st, port, sessions, results, log, prefix=""):
        seen["crawl"] = (port, log)
        st.add(f"{prefix}board: /x/ fits a phone screen", "fail", "545px wider than the screen")
        return True

    monkeypatch.setattr(run, "_demo_site", fake_site)
    monkeypatch.setattr(run, "_crawl", fake_crawl)
    monkeypatch.setattr(run.os, "killpg", lambda *a: None)
    monkeypatch.setattr(run.shutil, "which", lambda name: "/usr/bin/node")
    snaps = [
        {"month": 6, "ok": True, "path": "regression/out/simulation/month-06.dump"},
        {"month": 12, "ok": True, "path": "regression/out/simulation/month-12.dump"},
        {"month": 18, "ok": False, "path": ""},
    ]
    st = _Rows()
    run.crawl_snapshot(st, {"snapshots": snaps})
    assert seen["snapshot"].endswith("month-12.dump")
    assert seen["sessions"][0] == "snapshot-sessions"
    assert seen["port"] == run.SIM_CRAWL_PORT != run.PAGE_PORT
    assert seen["db"] != os.environ.get("REGRESSION_PAGES_DB", "hoa_reg_pages")
    assert st.rows == [
        (
            "snapshot crawl month 12: board: /x/ fits a phone screen",
            "fail",
            "545px wider than the screen",
        )
    ]
    st = _Rows()
    run.crawl_snapshot(st, {"snapshots": []})
    assert st.rows[0][:2] == ("snapshot crawl", "skip")


def test_the_simulation_stage_calls_the_snapshot_crawl(monkeypatch, tmp_path):
    called = []

    def fake_run(cmd, log, timeout=None):
        (tmp_path / "simulation.json").write_text(json.dumps(_data(stopped="")))
        return 0, ""

    monkeypatch.setattr(run, "run", fake_run)
    monkeypatch.setattr(run, "OUT", tmp_path)
    monkeypatch.setattr(run, "write_adversarial_findings", lambda data: None)
    monkeypatch.setattr(run, "crawl_snapshot", lambda st, data: called.append(data["snapshots"]))
    run.stage_simulation(_Rows())
    assert called and called[0][0]["month"] == 6


def test_the_crawl_never_opens_the_letters_for_owners_without_email_as_a_page():
    """Invitations links them once an owner has no email address: a PDF, not a page."""
    import re

    from django.urls import reverse

    js = (ROOT / "regression" / "pages.js").read_text()
    skip = re.search(r"/(\[\?&\]letters=1[^/]*)/", js)
    assert skip is not None
    assert re.search(skip[1], f"{reverse('invitations')}?letters=1")
    assert not re.search(skip[1], reverse("invitations"))


def test_the_crawl_expects_a_former_owners_requests_to_open_my_history():
    from django.urls import reverse

    js = (ROOT / "regression" / "pages.js").read_text()
    path = f"{reverse('requests')}?mine=1"
    assert f"former_owner: {{ '{path}': '{reverse('my_history')}' }}" in js
    assert "expectedRedirect(role, key, pattern(finalPath))" in js
    setup = (ROOT / "regression" / "page_setup.py").read_text()
    assert '"snapshot-sessions"' in setup and "passkey=False" in setup


@pytest.mark.django_db
def test_the_reserve_transfer_pack_codes_both_sides_beside_a_check_of_its_amount():
    """Seed 47, month 13 (0.62.x): a check for the storm invoice ($16,400) was
    written two days after the reserve-to-checking transfer of $16,400. The
    daily books run, and the treasurer's bank review, matched the reserve
    account's transfer line to that check on the amount alone, so the pack
    coded one side of the transfer. Neither may take a line for a vendor
    check whose number it does not carry."""
    from types import SimpleNamespace

    from community.models import Role
    from community.tests.factories import make_member
    from core.policy import SYSTEM
    from ledger.bankfeeds.matching import active_matches
    from ledger.books import coding, funds
    from ledger.books.models import Fund
    from ledger.models import AccountingSetup, BankConnection, BankTransaction
    from operations.models import ExpenseCategory, Invoice, InvoicePayment, Vendor
    from regression.simulation.scenario import money
    from regression.simulation.scenario.packs import claim_and_project as pack

    funds.ensure_default_categories()
    board = [make_member(board=True), make_member(board=True)]
    setup = AccountingSetup.get()
    setup.opening_cash_on = datetime.date(2026, 5, 31)
    setup.save()
    op = BankConnection.objects.create(provider="file", display_name="Op", created_by=board[0])
    rs = BankConnection.objects.create(provider="file", display_name="Rs", created_by=board[0])
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=0, actor=SYSTEM)
    cents = pack.BID_WIN[1]
    for n, (conn, amount, text) in enumerate(
        [(rs, -cents, "ONLINE TRANSFER TO CHECKING SIM"), (op, cents, "TRANSFER FROM SAVINGS SIM")]
    ):
        BankTransaction.objects.create(
            connection=conn,
            bank_id=f"sim-t{n}",
            posted_on=datetime.date(2026, 6, 15),
            amount_cents=amount,
            description=text,
            source="simplefin",
        )
    inv = Invoice.objects.create(
        vendor=Vendor.objects.create(name="Pond Pros (sim)", address="1 Sim Rd"),
        number="STORM-260607",
        invoice_date=datetime.date(2026, 6, 7),
        amount_cents=cents,
        category=ExpenseCategory.objects.create(code="5800", name="Repairs"),
        state="paid",
        entered_by=make_member(roles=[Role.MANAGER]),
    )
    InvoicePayment.objects.create(
        invoice=inv,
        paid_on=datetime.date(2026, 6, 17),
        method="check",
        reference="5012",
        amount_cents=cents,
        recorded_by=board[1],
    )
    sc = SimpleNamespace(world=SimpleNamespace(board=board))
    st = SimpleNamespace(notes={})
    assert coding.auto_match() == 0
    money._bank_review(sc)()
    assert not active_matches().exists()
    pack._code_transfer(sc, st)()
    assert len(st.notes["transfer_lines"]) == 2
    assert pack._transfer_ok(st.notes) == []


def test_db_level_attempts_sign_in_with_the_workflows_runtime_password(monkeypatch):
    """0.62.0 on the self-hosted runner: the simulation workflow sets only
    HOA_APP_DB_PASSWORD, so 44 database-level attempts were skipped."""
    from regression.simulation.scenario import adversarial

    monkeypatch.delenv("DB_APP_PASSWORD_FOR_TESTS", raising=False)
    monkeypatch.setenv("HOA_APP_DB_PASSWORD", "ci-app")
    assert adversarial.app_password() == "ci-app"
    monkeypatch.setenv("DB_APP_PASSWORD_FOR_TESTS", "other")
    assert adversarial.app_password() == "other"
    monkeypatch.delenv("DB_APP_PASSWORD_FOR_TESTS")
    monkeypatch.delenv("HOA_APP_DB_PASSWORD")
    assert adversarial.app_password() == "hoa_app"
