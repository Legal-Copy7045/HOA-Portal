"""The last update's log for Server tasks -> Show the last update log (0.80.0).

Run by the server agent (infra/poc/host-tasks.sh, kind ``update_log``) as
root, never by the portal. It reads the last 200 lines of the update agent's
log, keeps only the latest update run (from its last "=== ... update
requested" line, when there is one) and cleans every line before it leaves
the server: printable ASCII only, cut to 300 characters, and anything that
could be personal or secret replaced by "[hidden]": email addresses, URLs that
carry a user name or password, long hex or base64 runs (keys, tokens,
digests), and the value after words such as key, token, password or secret.
The cleaned text goes to stdout; the agent stores it on the task row.

Standard library only (the server's own python3), no network, no arguments
but the log's path. The portal cleans the text once more before showing it.
"""

from __future__ import annotations

import re
import sys
from collections import deque
from pathlib import Path

DEFAULT_LOG = "/var/log/hoa-portal-update.log"
MAX_LINES = 200
LINE_WIDTH = 300
HIDDEN = "[hidden]"

_RUN_START = re.compile(r"^=== .* update requested\b")
_NOT_PRINTABLE = re.compile(r"[^\x20-\x7e]")
# ANSI colour and cursor sequences (docker build output), before the rest goes.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-_]")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# scheme://user:password@host or scheme://token@host: the part before @ goes.
_URL_CREDENTIALS = re.compile(r"\b([a-z][a-z0-9+.-]*://)[^/\s@]+@", re.I)
# NAME=value / NAME: value where the name says key, token, password, secret,
# credential, auth or passphrase (DJANGO_SECRET_KEY=..., api_key: ..., token=...).
_NAMED_SECRET = re.compile(
    r"\b([A-Za-z0-9_.-]*(?:key|token|passw(?:or)?d|secret|credential|auth|passphrase)"
    r"[A-Za-z0-9_.-]*\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)",
    re.I,
)
# "Bearer <token>" and "Basic <value>" in a header someone printed.
_AUTH_HEADER = re.compile(r"\b(Bearer|Basic)\s+\S+", re.I)
# The rest of a line after "password" or "secret" (a prompt, a value printed
# without a separator): conservative, the words stay so the line still reads.
_SECRET_WORD = re.compile(r"\b(passwords?|passphrase|secrets?)\b(\s*\S.*)$", re.I)
# Long runs that look like a key, a token or a digest: 32 or more hex
# characters, or 24 or more base64 / base64url characters mixing letters and
# digits (a plain word or a path with no digit is left alone).
_HEX_RUN = re.compile(r"\b[0-9a-fA-F]{32,}\b")
_B64_RUN = re.compile(r"[A-Za-z0-9+/_-]{24,}={0,2}")


def _b64(match: re.Match) -> str:
    text = match.group(0)
    has_digit = any(c.isdigit() for c in text)
    has_letter = any(c.isalpha() for c in text)
    # A path or a long name made of words: letters, '/', '-', '_' and no digit.
    if not (has_digit and has_letter):
        return text
    # A file path with digits in it (a migration name, 0035_background_run.py)
    # has '/' or '_' between short words; a key is one unbroken run.
    parts = [p for p in re.split(r"[/_-]", text) if p]
    if len(parts) >= 3 and max(len(p) for p in parts) < 20:
        return text
    return HIDDEN


def clean_line(line: str) -> str:
    """One line as it may leave the server."""
    line = _ANSI.sub("", line)
    line = line.replace("\t", " ")
    line = _NOT_PRINTABLE.sub("", line)
    line = _URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}{HIDDEN}@", line)
    line = _EMAIL.sub(HIDDEN, line)
    line = _AUTH_HEADER.sub(lambda m: f"{m.group(1)} {HIDDEN}", line)
    line = _NAMED_SECRET.sub(lambda m: f"{m.group(1)}{HIDDEN}", line)
    line = _SECRET_WORD.sub(lambda m: f"{m.group(1)} {HIDDEN}", line)
    line = _HEX_RUN.sub(HIDDEN, line)
    line = _B64_RUN.sub(_b64, line)
    return line[:LINE_WIDTH].rstrip()


def latest_run(lines: list[str]) -> list[str]:
    """From the last "=== ... update requested" line on, or all of them."""
    for i in range(len(lines) - 1, -1, -1):
        if _RUN_START.match(lines[i]):
            return lines[i:]
    return lines


def read_tail(path: Path, count: int = MAX_LINES) -> list[str]:
    """The last ``count`` lines of the file (bytes decoded leniently)."""
    with path.open("rb") as handle:
        tail = deque(handle, maxlen=count)
    return [raw.decode("utf-8", "replace").rstrip("\r\n") for raw in tail]


def render(path: Path) -> str:
    if not path.is_file():
        return "The update log is empty: no update has run on this server yet."
    lines = latest_run(read_tail(path))
    cleaned = [clean_line(line) for line in lines]
    while cleaned and not cleaned[-1]:
        cleaned.pop()
    if not cleaned:
        return "The update log is empty: no update has run on this server yet."
    return "\n".join(cleaned[:MAX_LINES])


def main(argv: list[str]) -> int:
    path = Path(argv[1] if len(argv) > 1 else DEFAULT_LOG)
    try:
        print(render(path))
    except OSError as exc:
        print(f"The update log could not be read ({type(exc).__name__}).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
