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

The variables themselves come from ``core/child_env.py``.
"""

from __future__ import annotations

import subprocess  # nosec B404 - starts the test's own Python
import sys

from core.child_env import child_env, loader_env

__all__ = ["loader_env", "script_env"]


def script_env(env: dict[str, str]) -> dict[str, str]:
    """`env` plus the loader's variables, checked: the test's Python must start
    with it, or the test fails here saying why instead of on an empty result."""
    full = child_env(env)
    started = subprocess.run(  # nosec B603
        [sys.executable, "-I", "-c", "import cryptography"],
        env=full,
        capture_output=True,
        text=True,
        timeout=3 * 3600,
    )
    assert started.returncode == 0, (
        "the test's Python cannot start in the scripts' environment: " + started.stderr[-500:]
    )
    return full
