import os

import psycopg
import pytest
from django.db import connection

from core.tests import runner_python

runner_python.install()  # only with HOA_RUNNER_PYTHON=1


@pytest.fixture(autouse=True)
def _forget_environment_color():
    """The environment bar's per-process read (core.env_appearance) must not
    outlive a test's rolled-back database."""
    from core import env_appearance

    env_appearance.clear_cache()
    yield
    env_appearance.clear_cache()


@pytest.fixture
def app_role_connection(settings):
    """A raw connection to the *test* database as the runtime app role.

    Used to prove that Postgres itself (not just Django) enforces the
    append-only and no-DDL rules for the role web and worker run as.
    """
    params = connection.settings_dict
    conn = psycopg.connect(
        host=params.get("HOST") or "localhost",
        port=params.get("PORT") or 5432,
        dbname=params["NAME"],
        user=settings.DB_APP_ROLE,
        password=os.environ.get("DB_APP_PASSWORD_FOR_TESTS", "hoa_app"),
        autocommit=True,
    )
    try:
        yield conn
    finally:
        conn.close()


def _hold_began_before_the_run() -> None:
    """The migrations switch the pre-launch mail hold on at the moment they run. A test whose
    clock is put back near midnight (core/tests/clock.py) then held mail before the hold
    began, and nothing counted as held (#598 to #605)."""
    import datetime

    from django.db import connection
    from django.utils import timezone

    from comms.models import MailHold

    MailHold.objects.update(since=timezone.now() - datetime.timedelta(days=1))
    if getattr(connection, "_test_serialized_contents", None):
        # What a committed test's flush is followed by (core/tests/seeded_rows.py).
        connection._test_serialized_contents = connection.creation.serialize_db_to_string()


# --- Test databases under pytest-xdist: migrate once, copy per worker (D160) -------------
# pytest-django's own django_db_setup, except that an xdist worker gets a copy of
# one migrated template database instead of running every migration itself
# (core/tests/template_db.py). Everything else (one process, --reuse-db,
# --nomigrations, HOA_TEST_DB_TEMPLATE=0) is pytest-django's behaviour unchanged.


@pytest.fixture(scope="session")
def django_db_setup(
    request,
    django_test_environment,
    django_db_blocker,
    django_db_use_migrations,
    django_db_keepdb,
    django_db_createdb,
    django_db_modify_db_settings,
):
    from django.test.utils import setup_databases, teardown_databases
    from pytest_django.fixtures import _disable_migrations, _get_databases_for_setup

    from core.tests import template_db

    verbosity = request.config.option.verbose
    keepdb = django_db_keepdb and not django_db_createdb
    aliases, serialized_aliases = _get_databases_for_setup(request.session.items)
    if aliases and template_db.wanted(request.config, aliases, django_db_use_migrations, keepdb):
        with django_db_blocker.unblock():
            old_name = template_db.setup(
                request.config, verbosity, serialize=bool(serialized_aliases)
            )
            _hold_began_before_the_run()
        yield
        with django_db_blocker.unblock():
            try:
                template_db.teardown(old_name, verbosity)
            except Exception as exc:
                request.node.warn(
                    pytest.PytestWarning(f"Error when trying to teardown test databases: {exc!r}")
                )
        return

    if not django_db_use_migrations:
        _disable_migrations()
    with django_db_blocker.unblock():
        db_cfg = setup_databases(
            verbosity=verbosity,
            interactive=False,
            aliases=aliases,
            serialized_aliases=serialized_aliases,
            **({"keepdb": True} if keepdb else {}),
        )
        if "default" in aliases and django_db_use_migrations:
            _hold_began_before_the_run()
    yield
    if django_db_keepdb:
        # The kept database is used again as it is: put back the rows and id sequences
        # its last test emptied, which no later test did (#441 F001).
        from core.tests import seeded_rows, sequences

        with django_db_blocker.unblock():
            seeded_rows.restore_seeded_rows()
            if sequences.pending():
                sequences.restore()
    else:
        with django_db_blocker.unblock():
            try:
                teardown_databases(db_cfg, verbosity=verbosity)
            except Exception as exc:
                request.node.warn(
                    pytest.PytestWarning(f"Error when trying to teardown test databases: {exc!r}")
                )


# --- CI sharding (`pytest --shard K/N`) -------------------------------------------------
# Parallel CI jobs each run every Nth test (round robin over the collected
# order), so even the long cross-owner URL matrix is shared out. Locally,
# without the option, everything runs.


def pytest_addoption(parser):
    from core.tests import shuffle

    shuffle.add_option(parser)
    parser.addoption(
        "--shard",
        default="",
        help="Run only shard K of N (K/N, 0-based), e.g. --shard 1/4 (CI).",
    )
    parser.addoption(
        "--now",
        default=os.environ.get("HOA_TEST_NOW", ""),
        help=(
            "Run the whole session with the clock starting at this ISO time (UTC unless it "
            "says otherwise), e.g. --now 2026-12-01T04:30Z: the first of a month in UTC "
            "while it is still the last evening of the month in the community's time zone. "
            "Also HOA_TEST_NOW. Tests must pass at any time; this proves it for one."
        ),
    )
    parser.addoption(
        "--now-after-collection",
        default=os.environ.get("HOA_TEST_NOW_AFTER_COLLECTION", ""),
        help=(
            "Move the clock to this ISO time once the tests are collected, e.g. "
            "--now 2026-11-30T12:00-05:00 --now-after-collection 2026-12-01T00:30-05:00: "
            "a run that crosses midnight into the 1st after reading the date at import."
        ),
    )


# --- A chosen "now" for the whole run (`pytest --now ...`) -------------------------------
# Date-dependent tests have failed only on the 1st of a month or in the evening hours
# when the UTC date is already tomorrow. Running a suite at such a moment proves it
# does not depend on the day it runs. The clock ticks from the chosen time.

_session_clock = None


def parse_now(value: str):
    import datetime

    text = value.strip().replace("Z", "+00:00")
    try:
        moment = datetime.datetime.fromisoformat(text)
    except ValueError as exc:
        raise pytest.UsageError(
            f"--now must be an ISO date and time, e.g. 2026-12-01T04:30Z: {exc}"
        ) from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.UTC)
    return moment


def pytest_configure(config):
    global _session_clock
    from core.tests import ci_select, failfast, passed_once, sequences, shuffle

    ci_select.configure(config)
    failfast.configure(config)
    passed_once.configure(config)
    shuffle.configure(config)
    sequences.install()
    if getattr(config, "workerinput", None) is None:
        # The run's id (core/tests/seeded_copy.py: the demo seed kept for this run).
        import uuid

        config.hoa_test_run_id = uuid.uuid4().hex[:12]
    value = config.getoption("--now", default="")
    if config.getoption("--now-after-collection", default="") and not value:
        raise pytest.UsageError("--now-after-collection needs --now (the time at collection)")
    if not value:
        return
    import time_machine

    _session_clock = time_machine.travel(parse_now(value), tick=True)
    _session_clock.start()


def pytest_collection_finish(session):
    global _session_clock
    value = session.config.getoption("--now-after-collection", default="")
    if not value:
        return
    import time_machine

    if _session_clock is not None:
        _session_clock.stop()
    _session_clock = time_machine.travel(parse_now(value), tick=True)
    _session_clock.start()


def pytest_unconfigure(config):
    global _session_clock
    run_id = getattr(config, "hoa_test_run_id", "")
    if run_id and getattr(config, "workerinput", None) is None:
        from core.tests import seeded_copy

        seeded_copy.drop_run_seeds(run_id)
    if _session_clock is not None:
        _session_clock.stop()
        _session_clock = None


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    """pytest-xdist, controlling process: every worker gets the run's seed."""
    from core.tests import shuffle

    shuffle.configure_node(node.config, node)
    node.workerinput["hoa_test_run_id"] = getattr(node.config, "hoa_test_run_id", "")


def pytest_report_header(config):
    from core.tests import shuffle

    return shuffle.header(config)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    from core.tests import ci_select, passed_once, shuffle

    for line in shuffle.header(config):
        terminalreporter.write_line(line)
    if getattr(config, "workerinput", None) is None:
        lines = ci_select.summary_lines(config)
        lines += passed_once.summary_lines(config, terminalreporter)
        for line in lines:
            terminalreporter.write_line(line, bold=True)
            summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
            if summary:
                try:
                    with open(summary, "a", encoding="utf-8") as fh:
                        fh.write(f"**{line}**\n\n")
                except OSError:
                    pass


def shard_items(items, k: int, n: int):
    """The items of shard k of n: every nth item starting at k."""
    return [item for i, item in enumerate(items) if i % n == k]


def parse_shard(value: str) -> tuple[int, int] | None:
    if not value:
        return None
    k, _, n = value.partition("/")
    if not (k.isdigit() and n.isdigit()) or not 0 <= int(k) < int(n):
        raise pytest.UsageError("--shard must be K/N with 0 <= K < N, e.g. 0/4")
    return int(k), int(n)


def pytest_collection_modifyitems(config, items):
    from core.tests import ci_select, failfast, passed_once, shuffle

    shard = parse_shard(config.getoption("--shard"))
    if shard is not None:
        keep = shard_items(items, *shard)
        deselected = [item for item in items if item not in keep]
        if deselected:
            config.hook.pytest_deselected(items=deselected)
        items[:] = keep
    # Each test once per CI job (0.91.1, core/tests/passed_once.py): the tests
    # that passed in this job's affected step, on this commit, are deselected
    # (never skipped); HOA_TEST_PASSED_IN, unset locally.
    passed_once.deselect(config, items)
    # What a pull request leaves for the weekly run (D-CI-HALF, core/tests/ci_select.py):
    # deselected, never skipped; nothing on the weekly, manual or readiness runs.
    ci_select.select(config, items)
    # A shuffled order from a printed seed (0.89.0, core/tests/shuffle.py): the
    # shard's tests are picked first in CI's order, then shuffled.
    shuffle.reorder(config, items)
    # The last run's failures first (0.87.0), after the shard was picked so
    # each still runs in its own shard; nothing is left out
    # (core/tests/failfast.py, HOA_TEST_FAILFAST_FILE).
    failfast.reorder(config, items)


@pytest.fixture(autouse=True)
def _fresh_service_credentials():
    """Keys and connections (D93) keeps what it read for a few seconds per
    process: every test starts and ends with nothing remembered."""
    from core import credentials

    credentials.forget()
    yield
    credentials.forget()


@pytest.fixture
def high_security_level(db):
    """The High security level (D111): the two-person thresholds and rules as
    they were before the level existed. Tests written for those rules use it
    (autouse in their module); the level's own tests are core/tests/
    test_security_level.py."""
    from core import security_level

    security_level.set_initial(security_level.HIGH)


@pytest.fixture(autouse=True)
def _fresh_community_settings():
    """The community's time zone (D125) and logo (D126) are remembered for a
    few seconds per process: every test starts and ends with nothing remembered."""
    from community import branding, site_time
    from ledger import cashflow

    site_time.reset()
    branding._forget_logo()
    # The cash-flow warnings for My items are kept 10 minutes per process
    # (ledger.cashflow.warning_months): another test's rows must not show (0.89.0).
    cashflow._cache.clear()
    yield
    site_time.reset()
    branding._forget_logo()
    cashflow._cache.clear()


@pytest.fixture(autouse=True)
def _clock_on_the_modules_today(request):
    """Many test modules read the date once, at import (``TODAY = timezone.localdate()``),
    and build every date in their tests from it. A run that crosses midnight in the
    community's time zone (05:00 UTC in winter) then runs those tests on the next day:
    an approval "today" falls after a check issued on ``TODAY``, a reminder 30 days out
    is 29 days away, and on the 1st the month is a different one. For such a module,
    when the date has moved on since import, the clock is put back to the same time of
    day on the module's ``TODAY`` (and keeps ticking), so its tests see one day. A run
    that stays on one day is untouched (core/tests/test_local_dates.py).

    And every test stays on one day (0.120.1, ``core/tests/clock.py``): one that
    starts in the last half hour before midnight is put back to the start of
    that half hour, so it never starts on one day and checks on the next."""
    import contextlib
    import datetime

    from core.tests import clock

    if "fixed_day" in request.fixturenames:  # noon on its own day
        yield
        return
    today = getattr(request.module, "TODAY", None)
    with contextlib.ExitStack() as stack:
        if type(today) is datetime.date:
            from django.utils import timezone

            now = timezone.localtime()
            if now.date() != today:
                import time_machine

                moment = datetime.datetime.combine(today, now.time(), tzinfo=now.tzinfo)
                stack.enter_context(time_machine.travel(moment, tick=True))
        stack.enter_context(clock.one_day())
        yield


# --- A fixed day for tests whose result depends on the date (First-pass quality 3) -------
# Statements, month ends, "the next 90 days", deadlines: a test that calls such a
# helper without giving it a date runs on a fixed, ordinary day instead of the day
# the suite happens to run (core/tests/test_frozen_dates.py lists the ones that do
# not). Use it first, before the fixtures that make rows:
#     pytestmark = pytest.mark.usefixtures("fixed_day")      # a whole module
#     @pytest.mark.usefixtures("fixed_day")                   # one test or class
# A module may choose its day with FIXED_DAY = datetime.date(...); the clock stands
# at noon in the community's time zone and ticks. The fixture gives the date.

FIXED_DAY = (2026, 6, 15)


@pytest.fixture
def fixed_day(request):
    import datetime

    import time_machine
    from django.utils import timezone

    day = getattr(request.module, "FIXED_DAY", None) or datetime.date(*FIXED_DAY)
    noon = datetime.datetime.combine(day, datetime.time(12), tzinfo=timezone.get_default_timezone())
    with time_machine.travel(noon, tick=True):
        yield day


@pytest.fixture
def background_worker(django_capture_on_commit_callbacks):
    """``with background_worker(): client.post(...)`` runs the background
    runs the press queued (core/background.py) as the worker would, once
    the request's transaction commits. Without it nothing is run."""
    import contextlib
    from unittest import mock

    from core import background

    @contextlib.contextmanager
    def run():
        with (
            mock.patch("core.background._defer", side_effect=background.execute),
            django_capture_on_commit_callbacks(execute=True),
        ):
            yield

    return run


# --- A committed test leaves the seeded rows in place (0.86.0 CI fix) -------------------
# core/tests/seeded_rows.py: Django's flush at the end
# of a committed test empties the tables the data migrations seeded; under
# xdist's worksteal other tests can still follow it on the same worker.


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item, nextitem):
    yield
    from core.tests import seeded_rows, sequences

    committed = seeded_rows.committed(item)
    if not committed and not sequences.pending():
        return
    if nextitem is None:
        # The process's last test: the session's test databases are already torn
        # down here and the connections point at the real (empty) database again;
        # nothing runs after it, so there is nothing to put back (0.89.0: "relation
        # django_content_type does not exist" when a committed test ran last).
        return
    from pytest_django.plugin import blocking_manager_key

    blocker = item.config.stash.get(blocking_manager_key, None)
    if blocker is None:
        return
    with blocker.unblock():
        if committed:
            seeded_rows.restore_seeded_rows()
        # Id sequences a test reset (core/tests/sequences.py, 0.89.0): setval is
        # never rolled back, so put them where the test found them.
        if sequences.pending():
            sequences.restore()
