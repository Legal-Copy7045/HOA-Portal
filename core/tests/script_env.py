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

A runner's environment does not always carry LD_LIBRARY_PATH into the test
process (the owner's PC, 0.57.0: "libpython3.13.so.1.0: cannot open shared
object file"), so the running interpreter's own shared-library directory is
added to LD_LIBRARY_PATH as well whenever it holds libpython: a relocatable
Python (setup-python's tool cache) then starts wherever it was unpacked.
Still only the loader's variables are added.
"""

from __future__ import annotations

import glob
import os
import subprocess  # nosec B404 - starts the test's own Python
import sys
import sysconfig

LOADER_VARS = ("LD_LIBRARY_PATH",)


def python_libdirs() -> list[str]:
    """The running interpreter's shared-library directories that hold libpython
    (its build-time LIBDIR and, for a relocated Python, `<base_prefix>/lib`)."""
    found: list[str] = []
    for folder in (sysconfig.get_config_var("LIBDIR"), os.path.join(sys.base_prefix, "lib")):
        if not folder or folder in found or not os.path.isdir(folder):
            continue
        if glob.glob(os.path.join(glob.escape(folder), "libpython*.so*")):
            found.append(folder)
    return found


def loader_env() -> dict[str, str]:
    """The dynamic loader's variables from the test process, where set, with
    the interpreter's own libpython directory added to LD_LIBRARY_PATH."""
    env = {name: os.environ[name] for name in LOADER_VARS if os.environ.get(name)}
    parts = [p for p in env.get("LD_LIBRARY_PATH", "").split(os.pathsep) if p]
    parts += [folder for folder in python_libdirs() if folder not in parts]
    if parts:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(parts)
    return env


def script_env(env: dict[str, str]) -> dict[str, str]:
    """`env` plus the loader's variables, checked: the test's Python must start
    with it, or the test fails here saying why instead of on an empty result."""
    full = {**loader_env(), **env}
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
