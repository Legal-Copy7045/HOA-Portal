"""A stand-in for the owner's test computer, whose Python needs a variable to start.

On that runner (D160) Python is unpacked outside its usual folder and finds
its shared library only through ``LD_LIBRARY_PATH``. A child process started
with an environment that leaves the variable out dies there with exit code
127, and nowhere else: three releases in two days lost a CI run to it.

``HOA_RUNNER_PYTHON=1 pytest ...`` makes this computer's Python as particular:
``sys.executable``, ``python3`` on the PATH and the tools installed beside it
become small wrappers that refuse to start, with the loader's own words and
exit code, unless the variable came with them (the root ``conftest.py`` calls
``install``). A script that names ``/usr/bin/python3`` itself, or one run with
a PATH of only system folders, gets the system's Python, as on that runner.
"""

from __future__ import annotations

import atexit
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

from core.child_env import python_libdirs

SWITCH = "HOA_RUNNER_PYTHON"
PLACE = "HOA_RUNNER_PYTHON_PLACE"  # set by the first process, read by pytest-xdist's workers
VARIABLE = "LD_LIBRARY_PATH"
WORDS = (
    "error while loading shared libraries: "
    f"libpython{sys.version_info[0]}.{sys.version_info[1]}.so.1.0: "
    "cannot open shared object file: No such file or directory"
)


def wrapper(target: str, library: str) -> str:
    """The text of a command that starts ``target`` only when ``library`` is
    in the loader's variable. It uses nothing but the shell's own words, so
    an empty environment is refused by it and not by a missing tool."""
    return (
        "#!/bin/sh\n"
        f'case ":${{{VARIABLE}-}}:" in\n'
        f"  *:{shlex.quote(library)}:*) ;;\n"
        f'  *) echo "$0: "{shlex.quote(WORDS)} >&2; exit 127 ;;\n'
        "esac\n"
        f'exec {shlex.quote(target)} "$@"\n'
    )


def _needs_python(path: Path) -> bool:
    """Python itself, or a tool whose first line names a Python."""
    if path.name.startswith("python"):
        return True
    try:
        with path.open("rb") as handle:
            first = handle.readline(300)
    except OSError:
        return False
    return first.startswith(b"#!") and b"python" in first


def build(place: Path, executable: str) -> tuple[Path, Path]:
    """(the stand-in's Python, its library folder), made inside ``place``
    from the folder ``executable`` is in. The library folder is this Python's
    own where it has one, as on that runner."""
    own = python_libdirs()
    bin_dir, library = place / "bin", Path(own[0]) if own else place / "lib"
    bin_dir.mkdir()
    library.mkdir(exist_ok=True)
    for tool in Path(executable).parent.iterdir():
        if not tool.is_file() or not os.access(tool, os.X_OK):
            continue
        made = bin_dir / tool.name
        if _needs_python(tool):
            made.write_text(wrapper(str(tool), str(library)))
            made.chmod(0o755)
        else:
            made.symlink_to(tool)
    return bin_dir / Path(executable).name, library


def install() -> None:
    """Use the stand-in in this process and all it starts, when asked to."""
    if os.environ.get(SWITCH) != "1":
        return
    place = os.environ.get(PLACE)
    if place:  # a worker: the first process made it, and set the variables
        sys.executable = str(Path(place) / "bin" / Path(sys.executable).name)
        return
    place = tempfile.mkdtemp(prefix="hoa-runner-python-")
    atexit.register(shutil.rmtree, place, ignore_errors=True)
    python, library = build(Path(place), sys.executable)
    sys.executable = str(python)
    os.environ[PLACE] = place
    os.environ["PATH"] = os.pathsep.join([str(python.parent), os.environ.get("PATH", os.defpath)])
    before = os.environ.get(VARIABLE)
    os.environ[VARIABLE] = os.pathsep.join([str(library), *([before] if before else [])])
