"""The environment for a program this code starts with one of its own (D-CHILD-ENV).

A child that reads an untrusted file, or a script run by a test, gets a small
environment on purpose: none of the portal's settings or keys. Some builds of
Python cannot start in an empty one: a Python unpacked outside its usual
folder (the owner's test computer, D160) finds its shared library only through
``LD_LIBRARY_PATH``, and without it exits at once with 127. ``child_env`` gives
a child exactly what it is handed plus that one variable, so every such start
goes through here (``core/tests/test_child_env.py`` fails on one that doesn't).

A runner does not always carry the variable into this process either (0.57.0),
so the running interpreter's own library folder is added whenever it holds
libpython. Nothing of the portal is imported here.
"""

from __future__ import annotations

import glob
import os
import sys
import sysconfig
from collections.abc import Mapping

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


def loader_env(given: Mapping[str, str] | None = None) -> dict[str, str]:
    """The dynamic loader's variables from this process (or ``given``), where set, with the
    interpreter's own libpython directory added to LD_LIBRARY_PATH."""
    given = os.environ if given is None else given
    env = {name: given[name] for name in LOADER_VARS if given.get(name)}
    parts = [p for p in env.get("LD_LIBRARY_PATH", "").split(os.pathsep) if p]
    parts += [folder for folder in python_libdirs() if folder not in parts]
    if parts:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(parts)
    return env


def child_env(own: Mapping[str, str] | None = None) -> dict[str, str]:
    """The whole environment for a child: ``own`` and the loader's variables.
    A search path in ``own`` (a copy of this process's, say) goes first and is
    completed, never left without this Python's own library folder."""
    own = own or {}
    return {**own, **loader_env({**os.environ, **own})}
