"""Fixtures and the coverage recorder for the persona scenarios (B083).

* ``world``: the persona community (``personas.build``), built once for a run
  of this package's tests on a worker inside a transaction rolled back when
  the worker leaves the package (pytest's package scope: a worker that runs
  the scenario modules one after another builds it once, not once per module,
  0.86.0); each test runs in a savepoint inside it (as
  core/tests/test_mode_switch_sweep.py does). Every scenario module is marked
  ``django_db`` (``test_every_scenario_module_runs_in_savepoints``), so nothing
  a scenario does outlives its savepoint.
* ``as_``: ``as_("treasurer")`` is a Django test client signed in as that
  persona through the real sign-in pages (password, then the authenticator
  code); ``as_("anonymous")`` is a client signed in as nobody.
* ``effects``: the system side effects of a step: emails (Django's outbox),
  paper mailings queued, audit events, My items, background runs, all
  measured from a mark (``effects.mark()``) so a scenario asserts only what
  its own step did.
* ``@pytest.mark.scenario(function, persona=None)``: which function of the
  matrix (``matrix.FUNCTIONS``) and which persona a test exercises (a test
  parametrized with ``who`` names its persona by that parameter). Each
  result is written per worker to ``regression/out/scenarios/`` and
  ``python3 -m regression.scenarios.matrix`` turns them into the role x
  function coverage report.
* Environment switches (each off unless set; sub-folder conftests cannot add
  command-line options, so these are variables):
  ``SCENARIO_FUNCTION=<key>[,<key>]`` runs only those functions' scenarios;
  ``SCENARIO_SHUFFLE=<seed>`` shuffles the modules and the tests within each
  module (seeded, the same on every xdist worker) to show no scenario
  depends on another's order; ``PERSONA_MUTANT=<json>`` puts one mutant in
  for the whole run (``mutants.py``, used by ``mutate.py`` only);
  ``PERSONA_OUTPUTS=<dir>`` saves emails and PDFs (``outputs.py``).
"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.db import transaction

from core.tests import clock
from regression.scenarios import personas as P

OUT = Path(
    os.environ.get("SCENARIO_RESULTS_DIR")
    or Path(__file__).resolve().parent.parent / "out" / "scenarios"
)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "scenario(function, persona=None): the persona-suite function (and persona) a test covers",
    )
    config.addinivalue_line(
        "markers",
        "found_bug(note): a scenario that fails on a product bug the persona suite found "
        "(HANDBACK_persona_suite.md); it stays failing until the product is fixed",
    )
    config.addinivalue_line(
        "markers",
        "pending_feature(version): a scenario written against a documented feature whose "
        "branch is not merged yet; reconciled when it merges",
    )
    config.addinivalue_line(
        "markers",
        "quality_exempt(reason): a scenario that cannot meet the quality bar of quality.py, "
        "with the reason",
    )


HERE = Path(__file__).resolve().parent


def _in_suite(item) -> bool:
    return HERE in Path(str(item.fspath)).resolve().parents


def pytest_collection_modifyitems(config, items):
    """SCENARIO_FUNCTION selects; SCENARIO_SHUFFLE reorders (seeded)."""
    import random

    wanted = {f for f in os.environ.get("SCENARIO_FUNCTION", "").split(",") if f}
    if wanted:
        keep, drop = [], []
        for item in items:
            info = _scenario_of(item) if _in_suite(item) else None
            (keep if info and info["function"] in wanted else drop).append(item)
        if drop:
            config.hook.pytest_deselected(items=drop)
        items[:] = keep
    seed = os.environ.get("SCENARIO_SHUFFLE", "").strip()
    if seed:
        rng = random.Random(seed)  # noqa: S311  # nosec B311 - test order, not security
        suite = [i for i in items if _in_suite(i)]
        others = [i for i in items if not _in_suite(i)]
        modules: dict[str, list] = {}
        for item in suite:
            modules.setdefault(str(item.fspath), []).append(item)
        order = sorted(modules)
        rng.shuffle(order)
        shuffled = []
        for name in order:
            group = modules[name]
            rng.shuffle(group)
            shuffled.extend(group)
        items[:] = others + shuffled


@pytest.fixture(scope="session", autouse=True)
def _persona_mutant(django_db_setup):
    """PERSONA_MUTANT: one deliberate fault for this whole run (mutate.py)."""
    from regression.scenarios import mutants

    spec = mutants.current()
    if spec is not None:
        print(f"persona mutant: {mutants.apply(spec)}")
    yield


@pytest.fixture(scope="package")
def _persona_world(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        atomic = transaction.atomic()
        atomic.__enter__()
        try:
            # Built on one day, its moment kept: a scenario after midnight runs
            # at that moment (``world`` below; core/tests/clock.py, 0.120.1).
            with clock.one_day():
                built = P.build()
                built.ready = clock.ready()
            yield built
        finally:
            transaction.set_rollback(True)
            atomic.__exit__(None, None, None)


@pytest.fixture
def world(_persona_world, db, settings):
    with clock.at(_persona_world.ready):
        yield _fresh_logins(_persona_world)


def _fresh_logins(_persona_world):
    from django.core.cache import cache

    # Used authenticator codes and sign-in rate limits live in the cache:
    # each scenario signs its personas in afresh.
    cache.clear()
    # The world's User objects are shared by every scenario of the module, and
    # a savepoint rollback fires no signal: roles cached on them (policy's
    # roles generation) or fields a scenario changed in memory (a suspended
    # login) would leak into the next scenario in a shuffled order (found by
    # SCENARIO_SHUFFLE=11). Bump the generation as the role signals do and
    # reload each persona's login from the database.
    from core import policy

    policy.invalidate_roles()
    for persona in _persona_world.personas.values():
        user = persona.user
        if user is None:
            continue
        for attr in ("_roles_cache", "_preview_roles_cache", "_board_matrix_cache"):
            user.__dict__.pop(attr, None)
        user.refresh_from_db()
    return _persona_world


@pytest.fixture
def as_(world, client_factory):
    clients: dict[str, object] = {}

    def get(key: str):
        if key not in clients:
            client = client_factory()
            if key not in ("anonymous", "vendor"):
                P.sign_in(client, world[key])
            clients[key] = client
        return clients[key]

    return get


@pytest.fixture
def client_factory():
    from django.test import Client

    return lambda: Client()


class Effects:
    """What a step did beyond its page: counted from ``mark()``."""

    def __init__(self, world):
        from django.db import connection

        self.world = world
        # Work a step leaves for after its transaction commits (emails sent with
        # transaction.on_commit, the worker's runs): the scenario's outer
        # transaction never commits, so it is run here, as the commit would.
        self._commit_index = len(connection.run_on_commit)
        self.mark()

    def flush(self) -> None:
        """Run the after-commit callbacks registered since the last flush, the
        way Django's captureOnCommitCallbacks(execute=True) does."""
        from django.db import connection

        while len(connection.run_on_commit) > self._commit_index:
            callbacks = connection.run_on_commit[self._commit_index :]
            self._commit_index = len(connection.run_on_commit)
            for _sids, func, robust in callbacks:
                if robust:
                    with contextlib.suppress(Exception):  # robust callbacks may fail
                        func()
                else:
                    func()

    def mark(self) -> None:
        from django.core import mail

        self.flush()

        from audit.models import AuditEvent
        from comms.models import Mailing
        from core.models import BackgroundRun
        from core.scoping import system_access

        self._mail = len(mail.outbox)
        with system_access("persona effects"):
            self._audit = AuditEvent.objects.order_by("-id").values_list("id", flat=True).first()
            self._mailing = Mailing.objects.order_by("-id").values_list("id", flat=True).first()
            self._run = BackgroundRun.objects.order_by("-id").values_list("id", flat=True).first()

    # Emails --------------------------------------------------------------------------------
    @property
    def emails(self):
        from django.core import mail

        self.flush()

        return mail.outbox[self._mail :]

    def emailed(self, key_or_address: str) -> list:
        address = (
            self.world[key_or_address].email
            if key_or_address in self.world.personas
            else key_or_address
        )
        return [m for m in self.emails if address in (*m.to, *m.cc, *m.bcc)]

    # Paper mail ----------------------------------------------------------------------------
    @property
    def mailings(self):
        from comms.models import Mailing
        from core.scoping import system_access

        self.flush()

        with system_access("persona effects"):
            return list(Mailing.objects.filter(id__gt=self._mailing or 0).order_by("id"))

    def letters_for(self, key: str) -> list:
        """Queued mailings with a letter naming this persona."""
        pid = self.world[key].person.pk
        return [
            m for m in self.mailings if any(pid in (g.get("people") or []) for g in m.groups or [])
        ]

    # Nothing changed ---------------------------------------------------------------------
    # Audit actions a refusal or a sign-in may leave behind: refusals are
    # audited by design (ids only), so they are not "a change".
    QUIET_AUDIT = (
        "auth.",
        "phone_signin.",
        "policy.",
        "board.permission_narrowed_refused",
        "sysadmin.request",
    )

    def changes(self) -> dict:
        """What a step changed since the mark: emails, paper mailings,
        background runs, and audit events other than refusals and sign-ins."""
        audit = [
            e.action
            for e in self.audit()
            if not e.action.startswith(self.QUIET_AUDIT) and not e.action.endswith("_refused")
        ]
        return {
            "emails": len(self.emails),
            "mailings": len(self.mailings),
            "runs": len(self.runs()),
            "audit": audit,
        }

    def nothing_changed(self) -> bool:
        """A refused step left nothing behind: no email, no letter, no
        background run, no audited change (refusals themselves may be audited)."""
        c = self.changes()
        return not (c["emails"] or c["mailings"] or c["runs"] or c["audit"])

    # Audit ---------------------------------------------------------------------------------
    def audit(self, action: str | None = None):
        from audit.models import AuditEvent
        from core.scoping import system_access

        self.flush()

        with system_access("persona effects"):
            qs = AuditEvent.objects.filter(id__gt=self._audit or 0)
            if action:
                qs = qs.filter(action=action)
            return list(qs.order_by("id"))

    # Background work -------------------------------------------------------------------------
    def runs(self, kind: str | None = None):
        from core.models import BackgroundRun
        from core.scoping import system_access

        self.flush()

        with system_access("persona effects"):
            qs = BackgroundRun.objects.filter(id__gt=self._run or 0)
            if kind:
                qs = qs.filter(kind=kind)
            return list(qs.order_by("id"))


@pytest.fixture
def effects(world, mailoutbox):
    return Effects(world)


# --- Coverage recording -----------------------------------------------------------------------


def _scenario_of(item) -> dict | None:
    marker = item.get_closest_marker("scenario")
    if marker is None:
        return None
    function = marker.args[0] if marker.args else marker.kwargs.get("function")
    persona = marker.kwargs.get("persona") or (marker.args[1] if len(marker.args) > 1 else None)
    params = getattr(getattr(item, "callspec", None), "params", {})
    persona = params.get("who", persona)
    return {
        "function": function,
        "persona": persona or "*",
        "test": item.nodeid,
        "found_bug": item.get_closest_marker("found_bug") is not None,
        "pending": item.get_closest_marker("pending_feature") is not None,
        "variant": str(params["variant"]) if "variant" in params else "",
    }


_RESULTS: list[dict] = []


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    info = _scenario_of(item)
    if info is None:
        return
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        status = {"passed": "pass", "failed": "fail", "skipped": "skip"}[report.outcome]
        detail = ""
        if report.outcome == "failed":
            detail = str(report.longrepr).strip().splitlines()[-1][:300] if report.longrepr else ""
        _RESULTS.append({**info, "status": status, "detail": detail})


def pytest_sessionfinish(session):
    if not _RESULTS:
        return
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    # The coverage record is a report: it never fails a run (the gate runs the
    # tests as a user who cannot write regression/out/, as CI's checkout may).
    try:
        OUT.mkdir(parents=True, exist_ok=True)
        # SCENARIO_RESULTS_TAG (CI's affected step, 0.91.1): its own files, so the
        # whole-suite step, which skips what passed there, does not replace them.
        tag = os.environ.get("SCENARIO_RESULTS_TAG", "").strip()
        tag = "".join(c for c in tag if c.isalnum())
        (OUT / f"results-{tag + '-' if tag else ''}{worker}.json").write_text(
            json.dumps(_RESULTS, indent=1), encoding="utf-8"
        )
    except OSError as exc:
        print(f"persona suite: coverage results not written ({type(exc).__name__})")


@pytest.fixture
def variant(request, world, settings):
    """One declared state of the function's settings (``@variants.cases``),
    set through the real services as the president (audited) and read back;
    the savepoint rollback resets the rows, the caches are cleared after."""
    from regression.scenarios import variants

    v = request.param
    info = _scenario_of(request.node) or {}
    persona = info.get("persona")
    effects = request.getfixturevalue("effects") if "effects" in request.fixturenames else None
    variants.apply(
        v,
        world,
        settings,
        persona=None if persona == "*" else persona,
        as_=request.getfixturevalue("as_"),
    )
    if effects is not None:
        effects.flush()
        effects.mark()  # the scenario's effects start after the setting changed
    yield v
    variants.reset()


@pytest.fixture
def approve_communication(as_, background_worker):
    """Approve an owner communication on its page as a board member (0.83.0:
    one record, one approval by someone other than the writer), running the
    worker's email run as the worker would. Returns the communication."""
    from django.urls import reverse

    def go(who: str, comm=None):
        from comms.models import OwnerCommunication
        from core.scoping import system_access

        if comm is None:
            with system_access("persona communication"):
                comm = OwnerCommunication.objects.latest("id")
        with background_worker():
            response = as_(who).post(reverse("owner_communication_approve", args=[comm.pk]))
        assert response.status_code == 302, response.status_code
        return comm

    return go


@pytest.fixture(autouse=True)
def _persona_outputs(request, monkeypatch):
    """With PERSONA_OUTPUTS=<dir> set, save this scenario's emails and the PDFs
    its pages returned (regression/scenarios/outputs.py); otherwise nothing."""
    from regression.scenarios import outputs

    folder = outputs.root()
    if folder is None:
        yield
        return
    from django.test import Client

    pdfs: list[tuple[str, bytes]] = []
    original = Client.request

    def recording(self, **req):
        response = original(self, **req)
        if (response.get("Content-Type") or "").startswith("application/pdf"):
            if getattr(response, "streaming", False):
                data = b"".join(response.streaming_content)
                response.streaming_content = [data]  # still readable by the test
            else:
                data = response.content
            pdfs.append((req.get("PATH_INFO", ""), data))
        return response

    monkeypatch.setattr(Client, "request", recording)
    yield
    from django.core import mail

    info = _scenario_of(request.node) or {"function": "", "persona": "*"}
    persona = info["persona"] if info["persona"] != "*" else ""
    labels = {}
    world = request.node.funcargs.get("world") if hasattr(request.node, "funcargs") else None
    if world is not None:
        labels = {p.email.lower(): key for key, p in world.personas.items() if p.email}
    from regression.scenarios import matrix

    function = matrix.BY_KEY.get(info["function"])
    meta = {
        "test": request.node.nodeid,
        "persona": persona,
        "function": info["function"],
        "area": function.area if function else "",
        "variant": info.get("variant", ""),
    }
    try:
        outputs.save(
            folder / outputs.folder_name(request.node.nodeid, persona),
            meta=meta,
            messages=list(getattr(mail, "outbox", [])),
            pdfs=pdfs,
            labels=labels,
        )
    except OSError as exc:  # a report: never fails the scenario
        print(f"persona outputs not saved ({type(exc).__name__})")


@pytest.fixture
def run_tasks(monkeypatch):
    """Run every queued worker task at once, as the worker would after the
    commit (procrastinate's ``Task.defer`` calls the task itself). With
    ``effects`` the step's after-commit work runs on the next read, so a
    scenario sees what the task sent. A task given only its own queue lock
    (``configure(queueing_lock=...)``) runs too; one scheduled for later waits."""
    from procrastinate.tasks import Task

    ran: list[str] = []

    def defer(self, **kwargs):
        ran.append(self.name)
        if self.pass_context:  # what the worker passes on a job's first try
            job = SimpleNamespace(attempts=0)
            self.func(SimpleNamespace(job=job), **kwargs)
        else:
            self.func(**kwargs)
        return 0

    configure = Task.configure

    def configured(self, **options):
        return self if set(options) == {"queueing_lock"} else configure(self, **options)

    monkeypatch.setattr(Task, "defer", defer)
    monkeypatch.setattr(Task, "configure", configured)
    return ran
