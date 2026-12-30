"""The update-log cleaner, as the portal applies it a second time (0.80.0 R-3).

infra/poc/update_log.py cleans the log on the server; that file is not in the
image, so the same rules live here too. The block between the markers is
identical in both files (core/tests/test_update_log_task.py checks).
"""

from __future__ import annotations

import re

LINE_WIDTH = 300
HIDDEN = "[hidden]"

# --- cleaner start (core/log_clean.py keeps an identical copy; a test checks) ---
_NOT_PRINTABLE = re.compile(r"[^\x20-\x7e]")
# ANSI colour and cursor sequences (docker build output), before the rest goes.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-_]")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# scheme://user:password@host or scheme://token@host: the part before @ goes.
_URL_CREDENTIALS = re.compile(r"\b([a-z][a-z0-9+.-]*://)[^/\s@]+@", re.I)
_SECRET_NAME = r"(?:key|token|passw(?:or)?d|pass|pwd?|secret|credential|auth|passphrase|access)"  # noqa: S105  # nosec B105 - a pattern
# A value: quoted to its closing quote (one escaped inside it does not end
# it), quoted inside escaped JSON (to the quote with as many backslashes as the
# opening one), or the next word; a quote that never closes hides the rest of the line.
# Pieces written together are one value, as a shell reads them (ab"c d"e, 'it'\''s', #520),
# also after a closing quote unless a list or an object goes on right there (#615).
# Two backslashes are one written backslash: what follows them isn't escaped (#597).
_PIECE = (
    r"(?:(?P<esc2>\\+)\"(?:(?!(?<!\\)(?P=esc2)\").)*(?P=esc2)\""
    r"|\\\\|\\[^\\\"]|\"(?:[^\"\\]|\\.)*(?:\"|\\?$)|'(?:[^'\\]|\\.)*(?:'|\\?$)|\S)"
)
_VALUE = (
    r"((?:(?P<esc>\\+)\"(?:(?!(?<!\\)(?P=esc)\").)*(?:(?P=esc)\"|$)"
    r"|\"(?:[^\"\\]|\\.)*(?:\"|\\?$)|'(?:[^'\\]|\\.)*(?:'|\\?$))"
    r"(?:(?![,}\]])" + _PIECE + _PIECE.replace("esc2", "esc4") + r"*)?"
    r"|" + _PIECE.replace("esc2", "esc3") + r"+)"
)
# NAME=value / NAME: value where the name says key, token, password, pass,
# pw, secret, credential, auth, access or passphrase (DJANGO_SECRET_KEY=...,
# api_key: ..., SMTP_PASS=..., token=...), quoted names too ("smtp_pass": ...,
# CodeRabbit sweep).
_NAMED_SECRET = re.compile(
    r"(?<![A-Za-z0-9_.-])([A-Za-z0-9_.-]*"
    + _SECRET_NAME
    + r"[A-Za-z0-9_.-]*\\*[\"']?\s*[=:]\s*)"
    + _VALUE,
    re.I,
)
_CAPITAL_NAME = r"(?=[A-Z0-9_]*(?:KEY|TOKEN|PASSW|PASS|PWD|PW|SECRET|CREDENTIAL|AUTH|ACCESS))"  # nosec B105
# NAME value with only a space between, for names in capitals
# (POSTGRES_PASSWORD hunter2, export DB_APP_PASSWORD hunter2) (0.80.0 R-2).
_NAMED_SECRET_SPACED = re.compile(
    r"(?<![A-Za-z0-9])" + _CAPITAL_NAME + r"([A-Z0-9_]+\s+)"  # a name of any length (#527)
    # Names in a row: which value is whose can't be told, so the rest of the line goes (#537).
    r"(?:(?:" + _CAPITAL_NAME + r"[A-Z0-9_]+\s+)+\S.*|" + _VALUE + r")"
)
# Keys recognised by their prefix, whatever their body is made of.
_KNOWN_KEY = re.compile(
    r"\b(?:(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{6,}|whsec_[A-Za-z0-9+/=]{6,}"
    r"|gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|xox[abprs]-[A-Za-z0-9-]{6,}"
    r"|A[KS]IA[0-9A-Z]{16})"
)
# "Bearer <token>" and "Basic <value>" in a header someone printed.
_AUTH_HEADER = re.compile(r"\b(Bearer|Basic)\s+\S+", re.I)
# The rest of a line after "password" or "secret" (a prompt, a value printed
# without a separator): conservative, the words stay so the line still reads.
# Not \b: "_" is a word character, so DB_PASSWORD would not match.
_SECRET_WORD = re.compile(
    r"(?<![A-Za-z0-9])(passwords?|passphrase|secrets?)(?![A-Za-z0-9])(\s*\S.*)$", re.I
)
# IPv4 and IPv6 addresses (who connected from where is personal data).
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IPV6 = re.compile(
    r"(?<![\w:])(?:(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,7}:(?:[0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{1,4}){0,6})?"
    r"|::[0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{1,4}){0,6})(?![\w:])"
)
# Long runs that look like a key, a token or a digest: 32 or more hex
# characters, or 24 or more base64 / base64url characters mixing letters and
# digits (a plain word or a path with no digit is left alone).
_HEX_RUN = re.compile(r"\b[0-9a-fA-F]{32,}\b")
_B64_RUN = re.compile(r"[A-Za-z0-9+/_-]{24,}={0,2}")


LINE_READ = 4000  # what is read of a very long line; far more than is kept


def _b64(match: re.Match) -> str:
    text = match.group(0)
    has_digit = any(c.isdigit() for c in text)
    has_letter = any(c.isalpha() for c in text)
    parts = [p for p in re.split(r"[/_-]", text) if p]
    # A path or a long name made of words: no digit, and no part longer than
    # a word (a key with no digit in it is one long run, 0.80.0 R-2).
    if not has_letter or (not has_digit and max(len(p) for p in parts) <= 20):
        return text
    if not has_digit:
        return HIDDEN
    # A file path with digits in it (a migration name, 0035_background_run.py)
    # is short lowercase words between '/' or '_'; a key mixes cases (0.80.0
    # R-2: random tokens that happened to split into short parts got through).
    short_words = len(parts) >= 3 and max(len(p) for p in parts) < 20
    if short_words and text == text.lower() and "+" not in text:
        return text
    return HIDDEN


_WHOLE_ESCAPED = re.compile(r"(\\+)\".*\1\"")
_CUT = "\0"  # never in a line here: _NOT_PRINTABLE took it out


def _hide_value(match: re.Match) -> str:
    """A name with its value hidden. Backslashes and quotes read in more than one way
    (a shell's, a program's): when the value had one and a quote after it has no
    partner, the value went on, so the rest of the line goes too (#615)."""
    value, rest = match.group(0)[len(match.group(1)) :], match.string[match.end() :]
    odd = any(rest.count(q) % 2 for q in "\"'")
    more = odd and "\\" in value and not _WHOLE_ESCAPED.fullmatch(value)
    return f"{match.group(1)}{HIDDEN}{_CUT if more else ''}"


def clean_line(line: str, width: int = LINE_WIDTH) -> str:
    """One line as it may leave the server."""
    if len(line) > LINE_READ:
        # A web address at the cut can't be judged: one whose "@" was cut
        # off would show the password before it (#527).
        line = re.sub(r"://\S*$", "://" + HIDDEN, line[:LINE_READ])
    line = _ANSI.sub("", line)
    line = line.replace("\t", " ")
    line = _NOT_PRINTABLE.sub("", line)
    line = _URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}{HIDDEN}@", line)
    line = _EMAIL.sub(HIDDEN, line)
    line = _AUTH_HEADER.sub(lambda m: f"{m.group(1)} {HIDDEN}", line)
    line = _KNOWN_KEY.sub(HIDDEN, line)
    line = _NAMED_SECRET.sub(_hide_value, line).split(_CUT)[0]
    line = _NAMED_SECRET_SPACED.sub(_hide_value, line).split(_CUT)[0]
    line = _SECRET_WORD.sub(lambda m: f"{m.group(1)} {HIDDEN}", line)
    line = _IPV6.sub(HIDDEN, line)
    line = _IPV4.sub(HIDDEN, line)
    line = _HEX_RUN.sub(HIDDEN, line)
    line = _B64_RUN.sub(_b64, line)
    return line[:width].rstrip()


# --- cleaner end ---


def clean_text(text: str, limit: int) -> str:
    """Every line of ``text`` cleaned, capped at ``limit`` characters."""
    return "\n".join(clean_line(line) for line in (text or "").split("\n"))[:limit]
