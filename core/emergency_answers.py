"""What the emergency sheet says about where things are kept, typed in the
portal (D-EMERGENCY-SHEET, owner 2026-12-24: "can the emergency sheet hold the
values that are being handwritten in? my handwriting is terrible").

Each line is a place or a name, never a password: ``problem`` refuses what
looks like one. Together the lines say where the keys to everything are, so:

* they are stored sealed (``core.credentials``): one copy web opens to show and
  print them, one for the worker, which makes web's again after a restore or a
  new web key (``rewrap``) and reseals both when the server's key is replaced
  (``reseal``);
* only someone who may print the sheet reads them, after a fresh passkey or app
  check (``core.browser_ops_views``);
* audit events, emails, the masked copy and the help assistant never carry them.

``core.emergency_sheet`` says which lines there are, and compares only each
line's ``revision``, so the daily reminder opens nothing.
"""

from __future__ import annotations

import base64
import binascii
import re
import secrets
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core import credentials, pdf
from core.models import EmergencySheet, EmergencySheetAnswer

MAX_CHARS = 110
PRINT_WIDTH, PRINT_SIZE, PRINT_LINES = (
    240.0,
    pdf.WRITTEN_SIZE,
    2,
)  # the space for a line on the paper

LOST = "lost"  # among a line's copies: no key opened it when the keys were last replaced
TOO_LONG = "Too long for its place on the sheet. Shorten it."
LOCKED = "The server's keys are being replaced. Try again in a few minutes."


class AnswerError(ValueError):
    """Nothing was saved; the message is safe to show. ``problems``: by line."""

    def __init__(self, message: str, problems: dict[str, str] | None = None):
        super().__init__(message)
        self.problems = problems or {}


@dataclass(frozen=True)
class Answer:
    text: str = ""
    unused: bool = False
    readable: bool = True


# --- Never a password ---------------------------------------------------------------------

# "password: ...", "PIN 4471", "combination to the safe: 12-34-56", "password Hunter2",
# "the code for the safe is 4471", "combination of the safe 12-34-56"; not
# "the password is in the safe", "Password manager: Bitwarden" or "zip code 17055".
_NAMED = re.compile(
    r"(?<!zip )(?<!area )(?<!postal )"
    r"\b(?:pass ?(?:word|phrase|code)?|pwd?|pin|code|secret|combination|combo)s?\b"
    r"(?:\s*[:=]\s*\S|(?:\s+[a-z]+){1,3}\s*[:=](?!//)\s*[^\s,;]*\d"
    r"|(?:\s+[a-z]+){1,4}\s+(?:is|are)\s+[^\s,;]*\d"
    r"|\s+(?:is|are)\s+\S+\s*$"  # "Password is Swordfish", not "is in the safe"
    r"|\s*(?:is\s+|are\s+|[#\u2013\u2014-]\s*)?[^\s,;]*\d)",
    re.IGNORECASE,
)
# "safe: 12-34-56", "combination of the vault 12 34 56"
_DIAL = re.compile(
    r"\b(?:safe|vault|lock|lock ?box|padlock|combination|combo)\b.*"
    r"(?<![\d-])\d{1,2}(?:[ -]\d{1,2}){2}(?![\d-])",
    re.IGNORECASE,
)
_KEY = re.compile(
    r"\b(?:(?:sk|rk|pk|whsec|ghp|gho|xox[abp])[_-]|AKIA|AIza)[A-Za-z0-9_-]{8,}"
    r"|\b\d{4}(?:[ -]\d{4}){2,}\b"  # backup codes in groups
)
# Recovery codes and authenticator keys in groups of four: "K7QF 9ZTM 2XWB", "4821 9034".
_FOUR = re.compile(r"(?<![\w-])(?:[A-Za-z0-9]{4}[ -]){2,}[A-Za-z0-9]{4}(?![\w-])")
# A mailbox's app password: four groups of four letters, "abcd efgh ijkl mnop".
_APP = re.compile(r"(?<![\w-])[a-z]{4}(?:[ -][a-z]{4}){3}(?![\w-])", re.IGNORECASE)
_NO_WORD = re.compile(r"[^aeiouy]{3}", re.IGNORECASE)
_TWO_FOURS = re.compile(r"(?<![\w-])(?!(?:19|20)\d\d )\d{4} \d{4}(?![\w-])")
_ORDINAL = re.compile(r"\d+(?:st|nd|rd|th)", re.IGNORECASE)
_EMAILS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_EMAIL = re.compile(r"^[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}$")
_LINK = re.compile(r"^(?:https?://|(?=[a-z0-9.-]+\.[a-z]{2,}(?:[:/?#]|$)))([^/?#]*)(.*)$")
# Drawer-2b, 2nd-floor
_NUMBERED = re.compile(r"^(?:[A-Za-z]+[-#/]\d{1,3}[A-Za-z]?|\d{1,3}(?:st|nd|rd|th)-[A-Za-z]+)$")
# 17055-1234, 2026-12-24, 12-24-2026
_ZIP_OR_DATE = re.compile(r"^(?:\d{5}-\d{4}|\d{4}-\d\d-\d\d|\d{1,2}-\d{1,2}-\d{4})$")
_EXTENSION = re.compile(r"(?<=\d)(?:x|ext\.?)\d{1,6}$", re.IGNORECASE)
_PHONE_DIGITS = {7, 10, 11}
_FINE = {"1password", "1password's", "office365"}
_STRAIGHT = str.maketrans("\u2018\u2019\u201c\u201d", "''\"\"")


def _looks_made_up(word: str) -> bool:
    """One word that mixes letters and digits as a password, key or recovery code does."""
    word = _EXTENSION.sub("", word)
    if len(word) < 8 or word.lower() in _FINE or _NUMBERED.match(word):
        return False
    if re.fullmatch(r"[\d.-]+", word):
        digits = sum(c.isdigit() for c in word)
        return digits >= 8 and digits not in _PHONE_DIGITS and not _ZIP_OR_DATE.match(word)
    lower, upper = any(c.islower() for c in word), any(c.isupper() for c in word)
    digit = any(c.isdigit() for c in word)
    symbol = any(not c.isalnum() for c in word)
    inside = word.isalnum() and re.search(r"[A-Za-z]\d+[A-Za-z]", word)  # maple7742river
    mixed = lower + upper + symbol >= 2 or len(word) >= 16 or inside
    return bool(digit and (lower or upper) and mixed)


def _parts(word: str) -> list[str]:
    """What to look at in one word: "cell:717-555-0100" is two, an address its path."""
    if _EMAIL.match(word):
        return []
    link = _LINK.match(word)
    return re.split(r"[/?#&=]", link[2]) if link else word.split(":")


def _grouped(text: str) -> bool:
    """A code written in groups of four, at least two of them mixing letters and
    digits, or four groups of letters, at least two of which are no word."""
    if _TWO_FOURS.search(text):
        return True
    for found in _APP.finditer(text):
        if sum(bool(_NO_WORD.search(g)) for g in re.split(r"[ -]", found[0])) >= 2:
            return True
    for found in _FOUR.finditer(text):
        groups = re.split(r"[ -]", found[0])
        mixed = [
            g for g in groups if not g.isalpha() and not g.isdigit() and not _ORDINAL.fullmatch(g)
        ]
        if len(mixed) >= 2:
            return True
    return False


def looks_secret(text: str) -> bool:
    text = text.translate(_STRAIGHT)
    if _NAMED.search(text) or _DIAL.search(text) or _grouped(text):
        return True
    if _KEY.search(_EMAILS.sub(" ", text)):
        return True
    words = [w.strip(".,;:()\"'") for w in re.split(r"[\s,;]+", text)]
    # https://name:password@host carries a sign-in.
    if any((link := _LINK.match(w)) and "@" in link[1] for w in words):
        return True
    return any(_looks_made_up(p) for w in words for p in _parts(w))


def printed(text: str) -> list[str]:
    """The lines ``text`` takes on the paper."""
    return pdf.wrap_text(text, PRINT_SIZE, PRINT_WIDTH)


def problem(text: str) -> str:
    """Why this can't be saved, or ""."""
    if len(text) > MAX_CHARS:  # first: the checks below take long on a very long text
        return TOO_LONG
    if looks_secret(text):
        return (
            "This looks like a password, code or key. Say where it is kept instead, such as "
            "“Safe in the study”."
        )
    wide = any(pdf.text_width(w, PRINT_SIZE) > PRINT_WIDTH for w in text.split())
    if wide or len(printed(text)) > PRINT_LINES:
        return TOO_LONG
    if pdf.safe_text(text).count("?") > text.count("?"):
        return "The sheet can't print one of these characters. Use plain letters."
    return ""


# --- Sealing ------------------------------------------------------------------------------


def _name(slot: str) -> str:
    """Bound into the seal, so one line's words never open as another's."""
    return f"EMERGENCY_SHEET:{slot}"


def _b64(blob: bytes) -> str:
    return base64.b64encode(blob).decode()


@sensitive_variables("text")
def _seal(slot: str, text: str) -> dict[str, str]:
    name = _name(slot)
    return {
        credentials.public_key_id(): _b64(credentials.seal_for_worker(text, name, 0)),
        credentials.web_key_id(): _b64(credentials.seal_web(text, name, 0)),
    }


@sensitive_variables("text")
def _open(row, **keys) -> str | None:
    """The words, or None when no key held here opens a copy."""
    for copy in row.copies.values():
        try:
            return credentials.unseal(
                base64.b64decode(copy, validate=True), _name(row.slot), 0, **keys
            )
        except (credentials.Unreadable, binascii.Error):
            continue
    return None


# --- Reading and saving -------------------------------------------------------------------


def lock_lines() -> None:
    """One print, save, confirmation or change of the server's keys at a time, held to the
    end of the transaction: a line is never saved under a key being retired."""
    from core.locks import lock

    lock(EmergencySheet, 0)


def rows() -> list[EmergencySheetAnswer]:
    return list(EmergencySheetAnswer.objects.order_by("slot"))


def read(saved: list[EmergencySheetAnswer] | None = None) -> dict[str, Answer]:
    out = {}
    for row in rows() if saved is None else saved:
        if row.unused:
            out[row.slot] = Answer(unused=True)
            continue
        text = _open(row)
        out[row.slot] = Answer(text=text or "", readable=text is not None)
    return out


def version(saved: list[EmergencySheetAnswer]) -> str:
    """What a page was filled in from: another edit since then is never overwritten."""
    return "-".join(row.revision[:8] for row in saved)


@sensitive_variables("typed", "answer", "before", "problems")
def save(typed: dict[str, Answer], actor, *, seen: str) -> int:
    """Save the lines in ``typed``; how many changed. All or nothing, inside the
    caller's transaction and lock (``emergency_sheet.save_answers``)."""
    if credentials.rotating():
        raise AnswerError(LOCKED)
    saved = rows()
    if version(saved) != seen:
        raise AnswerError(
            "Someone else changed these lines while this page was open, so yours weren't saved. "
            "Open the page again to see theirs."
        )
    problems = {s: p for s, a in typed.items() if a.text and (p := problem(a.text))}
    if problems:
        raise AnswerError("Nothing was saved yet. Check the marked lines.", problems)
    by_slot, before = {row.slot: row for row in saved}, read(saved)
    changed = 0
    for slot, answer in typed.items():
        row, old = by_slot.get(slot), before.get(slot, Answer())
        if answer == old or (not old.readable and not answer.text and not answer.unused):
            continue  # the same, or a line no key opens now and nobody typed again
        changed += 1
        if not answer.text and not answer.unused:
            row.delete()
            continue
        try:
            copies = {} if answer.unused else _seal(slot, answer.text)
        except credentials.CredentialError as exc:
            raise AnswerError(str(exc)) from exc
        row = row or EmergencySheetAnswer(slot=slot)
        row.copies, row.unused = copies, answer.unused
        row.revision, row.by, row.at = secrets.token_hex(16), actor, timezone.now()
        row.save()
    return changed


# --- When the server's keys change (core.kek_rotation, in the worker) ---------------------


@sensitive_variables("text", "new_kek", "new_web_kek", "copies")
def reseal(new_kek: str, new_web_kek: str = "") -> None:
    """Add copies under the new keys, inside the rotation's transaction. Those under the
    keys in use stay, so the server can still go back to them. A save waits for this one,
    and then finds the keys being replaced."""
    lock_lines()
    for row in EmergencySheetAnswer.objects.select_for_update().filter(unused=False):
        text = _open(row)
        if text is None:  # already lost: the page asks for it again
            row.copies[LOST] = ""
            row.save(update_fields=["copies"])
            continue
        name = _name(row.slot)
        in_use = credentials._held_ids(None)
        copies = {k: v for k, v in row.copies.items() if k in in_use}
        copies[credentials.key_id(new_kek)] = _b64(credentials.seal(text, name, 0, kek=new_kek))
        if new_web_kek:
            copies[credentials.web_key_id(new_web_kek)] = _b64(
                credentials.seal_web(text, name, 0, web_kek=new_web_kek)
            )
        row.copies = copies
        row.save(update_fields=["copies"])


def left_behind() -> int:
    """Lines no key opens now that were not lost before the keys were replaced: saved
    between ``reseal`` and the restart, when that took longer than saving waits (#725)."""
    return sum(
        LOST not in row.copies and _open(row) is None
        for row in EmergencySheetAnswer.objects.filter(unused=False)
    )


@sensitive_variables("text")
def rewrap() -> int:
    """Web's copy again where the web key in use has none (after a restore)."""
    web_id, made = credentials.web_key_id(), 0
    for pk, copies in EmergencySheetAnswer.objects.filter(unused=False).values_list("pk", "copies"):
        if web_id in copies:
            continue
        with transaction.atomic():
            row = EmergencySheetAnswer.objects.select_for_update().filter(pk=pk).first()
            text = None if row is None or row.unused else _open(row, use_web=False)
            if text is None:
                continue
            row.copies[web_id] = _b64(credentials.seal_web(text, _name(row.slot), 0))
            row.save(update_fields=["copies"])
        made += 1
    return made
