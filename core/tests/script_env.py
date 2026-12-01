"""The environment the server-script tests run the scripts in (tests only).

The tests run infra/poc scripts with a deliberately small environment (their
own PATH and the variables under test) so a script never leans on something
it would not have on the server. The one thing kept from the test process is
what the dynamic loader needs to start the test's own Python: a Python set up
by actions/setup-python outside its usual folder (a self-hosted runner, D160)
finds its shared library only through LD_LIBRARY_PATH, so with the variable
dropped `sys.executable` (and `python3` from that folder) exits at once with
"error while loading shared libraries", and a script that tolerates a missing
Python quietly does nothing. Keeping the loader's variables changes nothing a
script reads.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404 - starts the test's own Python
import sys

LOADER_VARS = ("LD_LIBRARY_PATH",)


def loader_env() -> dict[str, str]:
    """The dynamic loader's variables from the test process, where set."""
    return {name: os.environ[name] for name in LOADER_VARS if os.environ.get(name)}


def script_env(env: dict[str, str]) -> dict[str, str]:
    """`env` plus the loader's variables, checked: the test's Python must start
    with it, or the test fails here saying why instead of on an empty result."""
    full = {**loader_env(), **env}
    started = subprocess.run(  # nosec B603
        [sys.executable, "-I", "-c", "import cryptography"],
        env=full,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert started.returncode == 0, (
        "the test's Python cannot start in the scripts' environment: " + started.stderr[-500:]
    )
    return full
