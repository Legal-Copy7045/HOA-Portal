"""A program started with an environment of its own must still be able to
start Python on every test computer (D-CHILD-ENV)."""

from __future__ import annotations

import os
import subprocess  # nosec B404 - this interpreter and a stand-in for it
import sys
from collections import Counter
from pathlib import Path

import pytest

from core import child_env as child_env_module
from core.child_env import child_env, loader_env
from core.guard_inventory import _tracked
from core.tests import runner_python
from core.tests.child_starts import unsafe_in, unsafe_starts

ROOT = Path(__file__).resolve().parents[2]
FOLLOWED_BY_HAND = {
    # The whole of this process's environment (``Store._command``), handed over
    # in a pair, which the reader of the source does not follow. An edit to
    # that file makes every test computer build its test database again.
    "core/tests/template_db.py": 2,
    # These hand on their caller's options: the whole environment, or it less
    # the names of other database servers.
    "regression/gate.py": 1,
    "scripts/dev_cleanup.py": 1,
    "core/tests/test_child_env.py": 1,  # ``_start``, which leaves it out on purpose
}
# Tests written before the helper. They start no Python this way, or start one
# that is found anyway: all pass with HOA_RUNNER_PYTHON=1. Their change to the
# helper is made and waits for a release with room. Lower a number, never raise it.
NOT_YET_MOVED = {
    "core/tests/test_backup_schedule.py": 1,
    "core/tests/test_catch_up_part36_scripts.py": 1,
    "core/tests/test_ci_local_runner.py": 2,
    "core/tests/test_ci_mirror.py": 3,
    "core/tests/test_compose_together.py": 1,
    "core/tests/test_egress_firewall.py": 4,
    "core/tests/test_empty_database.py": 1,
    "core/tests/test_failfast.py": 1,
    "core/tests/test_free_disk.py": 4,
    "core/tests/test_host_tasks_agent.py": 1,
    "core/tests/test_infra_scripts.py": 4,
    "core/tests/test_install.py": 2,
    "core/tests/test_install_progress.py": 2,
    "core/tests/test_livepatch_reboot.py": 1,
    "core/tests/test_passed_once.py": 1,
    "core/tests/test_privacy_guard.py": 8,
    "core/tests/test_release_preview_agent.py": 2,
    "core/tests/test_restore_agent.py": 1,
    "core/tests/test_restore_manifest.py": 1,
    "core/tests/test_server_updates.py": 1,
    "core/tests/test_store_and_worker_hardening.py": 1,
    "core/tests/test_test_alert.py": 1,
    "core/tests/test_tunnel_guard.py": 3,
    "core/tests/test_update_agent_result.py": 1,
    "core/tests/test_update_reasons.py": 1,
    "core/tests/test_update_running_version.py": 1,
    "regression/tests/test_nightly_walkthrough.py": 1,
    "regression/tests/test_parallel_runs.py": 1,
    "regression/tests/test_release_logs.py": 1,
    "regression/tests/test_weekly_scan.py": 2,
}


def test_every_program_started_with_its_own_environment_can_start_python():
    found = unsafe_in(ROOT, _tracked("*.py"))
    known = FOLLOWED_BY_HAND | NOT_YET_MOVED
    count = Counter(f.rsplit(":", 1)[0] for f in found)
    assert {name: count[name] for name in known if count[name] < known[name]} == {}, (
        "fewer than listed: lower the number here"
    )
    rest = [f for f in found if count[name := f.rsplit(":", 1)[0]] > known.get(name, 0)]
    assert not rest, (
        "started with an environment that may leave out LD_LIBRARY_PATH, without which Python "
        "does not start on the owner's test computer. Pass env=child_env({...}) from "
        "core.child_env (a test that runs a server script: script_env): " + ", ".join(rest)
    )


@pytest.mark.parametrize(
    "start",
    [
        "subprocess.run(c, env={})",
        "subprocess.run(c, env={'PATH': '/usr/bin'})",
        "subprocess.Popen(c, env={'PATH': os.environ['PATH']})",
        "subprocess.run(c, env={k: os.environ[k] for k in ('HOME',)})",
        "e = {'A': '1'}\nsubprocess.check_output(c, env=e)",
        "def f(env):\n    subprocess.run(c, env=env)",
        "def f(env):\n    subprocess.run(c, env={'A': '1', **env})",
        "def _env():\n    return {}\nsubprocess.run(c, env=_env())",
        "e = dict(os.environ)\ndef f():\n    e = {}\n    subprocess.run(c, env=e)",
        "e = child_env()\nif x:\n    e = {}\nsubprocess.run(c, env=e)",
        "subprocess.run(c, env=child_env() if x else {})",
        "import subprocess as sp\nsp.run(c, env={})",
        "from subprocess import run as go\ngo(c, env={})",
        "module.subprocess.run(c, env={})",
        "asyncio.create_subprocess_exec('x', env={})",
        "os.execve(p, a, {})",
        "e = e\nsubprocess.run(c, env=e)",
        "def f(**kw):\n    subprocess.run(c, **kw)",
        "o = {'env': {}}\nsubprocess.run(c, **o)",
        "e = child_env()\nfor e in x:\n    subprocess.run(c, env=e)",
        "def f(env=None):\n    if env is None:\n        env = child_env()\n"
        "    subprocess.run(c, env=env)",
        "env = child_env()\nf = lambda env: subprocess.run(c, env=env)",
        "env = child_env()\ndef f(**env):\n    subprocess.run(c, env=env)",
    ],
    ids=[
        "empty",
        "only_a_path",
        "one_variable_of_ours",
        "picked_variables",
        "through_a_name",
        "handed_in",
        "handed_in_and_spread",
        "from_a_function",
        "nearest_name_wins",
        "one_of_two_values",
        "one_of_two_branches",
        "module_renamed",
        "function_renamed",
        "through_another_module",
        "asyncio",
        "by_place",
        "names_itself",
        "options_handed_in",
        "options_with_one",
        "set_in_a_loop",
        "handed_in_or_the_helper",
        "handed_to_a_lambda",
        "all_that_was_handed_in",
    ],
)
def test_the_guard_names_a_start_that_skips_the_helper(start):
    assert len(unsafe_starts(start)) == 1


@pytest.mark.parametrize(
    "start",
    [
        "subprocess.run(c)",
        "subprocess.run(c, env=None)",
        "subprocess.run(c, env=child_env({'PATH': '/usr/bin'}))",
        "subprocess.run(c, env=script_env({}))",
        "subprocess.run(c, env={**loader_env(), 'A': '1'})",
        "subprocess.run(c, env={**os.environ, 'A': '1'})",
        "subprocess.run(c, env=os.environ | {'A': '1'})",
        "e = os.environ.copy()\ne['A'] = '1'\nsubprocess.run(c, env=e)",
        "def _env():\n    env = dict(os.environ)\n    return env\n"
        "def f():\n    env = _env()\n    subprocess.run(c, env=env)",
        "def f(env=None):\n    subprocess.run(c, env=None if env is None else child_env(env))",
        "client.run(c, env={})",
        "o = {'check': False}\nsubprocess.run(c, **o)",
    ],
    ids=[
        "no_environment",
        "none",
        "child_env",
        "script_env",
        "loader_env_spread",
        "ours_spread",
        "ours_joined",
        "a_copy_of_ours",
        "a_function_of_the_file",
        "none_or_child_env",
        "not_a_program",
        "options_without_one",
    ],
)
def test_the_guard_leaves_a_safe_start_alone(start):
    assert unsafe_starts(start) == []


def test_a_child_gets_what_it_is_handed_and_the_loaders_variable_only(monkeypatch):
    monkeypatch.setattr(child_env_module, "python_libdirs", lambda: ["/pretend/python/lib"])
    monkeypatch.setenv("DJANGO_SECRET_KEY", "test-value-not-real")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/pretend/lib")
    paths = os.pathsep.join(["/pretend/lib", "/pretend/python/lib"])
    assert child_env() == {"LD_LIBRARY_PATH": paths}
    assert child_env({"PATH": "/usr/bin"}) == {"LD_LIBRARY_PATH": paths, "PATH": "/usr/bin"}
    assert child_env({"LD_LIBRARY_PATH": "/own"}) == {
        "LD_LIBRARY_PATH": os.pathsep.join(["/own", "/pretend/python/lib"])
    }
    assert child_env({"LD_LIBRARY_PATH": ""}) == {"LD_LIBRARY_PATH": "/pretend/python/lib"}


@pytest.fixture
def particular_python(tmp_path, monkeypatch):
    """This test's ``sys.executable`` is as particular as the runner's."""
    python, library = runner_python.build(tmp_path, sys.executable)
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setenv("LD_LIBRARY_PATH", str(library), prepend=os.pathsep)
    return python


def _start(python, env):
    return subprocess.run(  # noqa: S603  # nosec B603
        [str(python), "-I", "-c", "print('started')"],
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )


def test_the_stand_in_starts_only_with_the_loaders_variable(particular_python):
    refused = _start(particular_python, {"PATH": os.environ["PATH"]})
    assert refused.returncode == 127 and "libpython" in refused.stderr
    assert _start(particular_python, {}).returncode == 127
    assert _start(particular_python, loader_env()).stdout == "started\n"


def test_the_switch_changes_this_process_and_what_it_starts():
    code = (
        "import os, subprocess, sys\n"
        "from core.tests import runner_python\n"
        "real = sys.executable\n"
        "runner_python.install()\n"
        "made = sys.executable\n"
        "assert made != real\n"
        "go = lambda env: subprocess.run(['python3', '-c', ''], env=env).returncode\n"
        "assert go(None) == 0\n"
        "assert go({'PATH': os.environ['PATH']}) == 127\n"
        "sys.executable = real\n"
        "runner_python.install()\n"  # as a worker of pytest-xdist does
        "assert sys.executable == made\n"
    )
    env = {k: v for k, v in os.environ.items() if k != runner_python.PLACE}
    done = subprocess.run(  # noqa: S603  # nosec B603
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=child_env({**env, runner_python.SWITCH: "1"}),
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert done.returncode == 0, done.stderr


def _pdf() -> bytes:
    from io import BytesIO

    from pypdf import PdfWriter

    out, made = BytesIO(), PdfWriter()
    for _ in range(2):
        made.add_blank_page(612, 792)
    made.write(out)
    return out.getvalue()


def _webp() -> bytes:
    from io import BytesIO

    from PIL import Image

    out = BytesIO()
    Image.new("RGB", (40, 30), "green").save(out, "WEBP")
    return out.getvalue()


def _bill_text():
    from operations import pdf_text

    return pdf_text.pdf_text(_pdf())[1]  # whether it was read to its end


def _first_page():
    from documents import pdf_cut

    return pdf_cut.first_pages(_pdf(), 1)


def _paper_sheets():
    from documents import pdf_sheets

    return pdf_sheets.sheets(_pdf(), 2).data


def _photo():
    from documents import heic

    return heic.to_jpeg(_webp())


@pytest.mark.parametrize("read", [_bill_text, _first_page, _paper_sheets, _photo])
def test_each_reader_of_uploads_starts_on_the_owners_test_computer(particular_python, read):
    assert read()
