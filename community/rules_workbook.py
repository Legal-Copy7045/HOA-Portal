"""Community settings as a workbook (D-RULESBOOK, owner 2026-12-12).

The owner's request: "turn this workbook into an uploadable capability to set
the values and citations on the portal". The board downloads every setting
as an Excel workbook (:func:`export_xlsx`: one row per setting, with its key,
what it is for, where its value usually comes from, the value and citation
recorded today), fills in the Value and Citation columns from the
Declaration, Bylaws, Rules and board resolutions, and uploads it.

Upload is two steps, and nothing is saved by the first:

1. :func:`check` reads the file (hostile input: the same archive limits as
   the register import, read-only, cached values only, no formulas, links or
   macros), finds the sheet whose header row has the "Setting key" and
   "Value" columns, and checks every filled row through the same input rules
   as Community settings (``rule_input.to_stored``, ``rules.validate_value``,
   ``rules.citation_problem``). It sorts the rows into changes, changes that
   will wait (a loosened control, ``core.rule_guard``), rows left out with
   their reason, and rows that change nothing.
2. :func:`apply` saves the changes, in one transaction, each through
   ``services.set_rule`` (the same permission, checks, audit event
   ``community.rule_changed``, waiting loosenings and notices as a change typed
   on Community settings), then records one ``community.rules_imported``
   event with the counts. The changes travel from the preview to the confirm
   step signed (:func:`sign` / :func:`unsign`, tied to the login, an hour at
   most) and are checked again before anything is saved.

A blank Value leaves the setting as it is; ``(blank)`` records a blank value
(an answer such as "no cap") with its citation. Rules with their own page
stay there: the monthly assessment (scheduled by month, D149) and the
privacy setting that needs a fresh check (D184). The file is never stored;
nothing from it is logged or audited except counts.

Who: the board (``community.manage_rules``), as on Community settings.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

from django.core import signing
from django.db import transaction

from audit.services import record_event
from core import policy

PERMISSION = "community.manage_rules"
MAX_BYTES = 2_000_000
MAX_ROWS = 1000
MAX_BLANK_RUN = 200  # empty rows in a row before the rest of a sheet is ignored
MAX_COLUMNS = 40
MAX_SHEETS = 20
SIGN_SALT = "community.rules_workbook"
SIGN_MAX_AGE = 3600  # seconds a preview stays good for
BLANK_WORD = "(blank)"
SHEET_NAME = "Settings"
# Header names the reader looks for (any case). The analysis workbook the
# owner shares may call the columns "Value to set" and "Citation to record".
KEY_HEADERS = ("setting key", "key")
VALUE_HEADERS = ("value", "value to set")
CITATION_HEADERS = ("citation", "citation to record")
NOTES_HEADERS = ("notes",)
# Rules set on their own page, never from a workbook.
OWN_PAGE = {
    "dues.monthly_cents": (
        "The monthly assessment is scheduled from a month on Community settings (or by "
        "adopting a budget)."
    ),
}


class WorkbookError(ValueError):
    """A message people can read."""


@dataclass
class Row:
    row: int  # the row number in the sheet
    key: str
    label: str = ""
    group: str = ""
    value: str = ""  # stored form
    shown: str = ""  # as people read it
    citation: str = ""
    notes: str = ""
    current: str = ""  # as people read it
    current_citation: str = ""
    reason: str = ""  # why it is left out, or why it waits
    typed: str = ""  # as written in the workbook (what a confirm checks again)


@dataclass
class Check:
    sheet: str = ""
    changes: list[Row] = field(default_factory=list)
    waiting: list[Row] = field(default_factory=list)
    left_out: list[Row] = field(default_factory=list)
    unchanged: int = 0
    ignored_blank: int = 0

    @property
    def to_save(self) -> list[Row]:
        return self.changes + self.waiting


def _require(actor) -> None:
    policy.require(actor, PERMISSION)


# --- Download -------------------------------------------------------------------------------

HEADERS = [
    "Setting key",
    "Area",
    "Setting",
    "Needs",
    "Value",
    "Citation",
    "Notes",
    "Recorded value",
    "Recorded citation",
    "What it is for",
    "Where the value usually comes from",
    "Pennsylvania law (summary)",
    "Portal default",
]
# A3 (owner 2026-12-12): what each row needs, so the citations can be fixed a round at a time.
NEEDS_WORDS = {
    "documents": "Citation needed (a document sets it)",
    "board_call": "Board's call (citation optional)",
    "law": "Set by law (cited for you)",
    "optional": "Optional (a source is welcome, never needed)",
    "operational": "Working choice (no citation)",
}
INSTRUCTIONS = [
    "How to use this workbook",
    "",
    "1. On the Settings sheet, type the value in the Value column and where it comes from in "
    "the Citation column (for example Declaration § 8.2, Bylaws § 2.6, Rules 5.6, Board "
    "resolution 2027-01-15).",
    "The Needs column says what each row needs; rows that still need a value or citation "
    "come first. Upload, check, save, and repeat as the documents are adopted.",
    "2. Leave Value blank to keep a setting as it is. Type (blank) to record an empty value "
    "on purpose, with its citation.",
    "3. Type money in dollars (40.00), percents as numbers (3 or 3%), days as whole numbers, "
    "yes or no for switches, and choices by their name.",
    "4. Upload the workbook on Community settings: Import from a workbook. You see every change "
    "with its citation before anything is saved.",
    "",
    "Only the Setting key, Value, Citation and Notes columns are read. The other columns are "
    "there to help you; changing them does nothing.",
    "The monthly assessment is set on Community settings (it starts from a chosen month), "
    "not from this workbook.",
    "",
    "The Pennsylvania law summaries are orientation only, not legal advice.",
]


def _shown(spec, raw) -> str:
    from community.rules import value_display

    if raw in (None, ""):
        return ""
    return str(value_display(spec, raw))


def export_rows() -> list[list[str]]:
    from community.models import GoverningRule
    from community.pa_law import guide
    from community.rule_input import to_typed
    from community.rules import REGISTRY, citation_kind, group_title, rules_needing_attention

    needing = {s.key for s in rules_needing_attention()}
    recorded = {r.key: r for r in GoverningRule.objects.filter(key__in=list(REGISTRY))}
    rows = []
    for key, spec in REGISTRY.items():
        row = recorded.get(key)
        stored = row.value if row else ""
        g = guide(key)
        rows.append(
            [
                key,
                group_title(spec.group),
                spec.shown_label,
                ("Needs attention: " if key in needing else "") + NEEDS_WORDS[citation_kind(spec)],
                to_typed(spec, stored) if stored else "",
                (row.citation if row else "") or "",
                "",
                _shown(spec, stored),
                (row.citation if row else "") or "",
                spec.shown_help,
                g.source if g else "",
                g.law if g else "",
                _shown(spec, spec.default),
            ]
        )
    # A3: the rows that still need work first, then the rest in the usual order.
    rows.sort(key=lambda r: not r[3].startswith("Needs attention"))
    return rows


def export_xlsx(*, actor) -> bytes:
    """The workbook: the Settings sheet first (the one an upload reads), then
    How to use. Every cell is text, so Excel keeps "3" a 3 and not 300%."""
    _require(actor)
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME
    ws.append(HEADERS)
    for row in export_rows():
        ws.append([_text_cell(v) for v in row])
    fill = PatternFill("solid", fgColor="F3F3F3")
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = fill
    for letter, width in zip(
        "ABCDEFGHIJKLM", (30, 20, 40, 26, 16, 30, 20, 16, 30, 50, 22, 60, 14), strict=True
    ):
        ws.column_dimensions[letter].width = width
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            cell.number_format = "@"
    ws.freeze_panes = "E2"
    how = wb.create_sheet("How to use")
    for line in INSTRUCTIONS:
        how.append([line])
    how.column_dimensions["A"].width = 110
    how["A1"].font = Font(bold=True)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _text_cell(value: str) -> str:
    # Formula injection guard (core.lists.safe_cell); the reader undoes it exactly.
    from core.lists import safe_cell

    return safe_cell(value or "")


# --- Reading --------------------------------------------------------------------------------


def _norm(text) -> str:
    return " ".join(str(text or "").strip().lower().split())


def _find(header: list[str], names: tuple[str, ...]) -> int | None:
    for i, h in enumerate(header):
        if h in names:
            return i
    return None


def read(data: bytes) -> tuple[str, list[dict]]:
    """The sheet's name and its filled rows ({row, key, value, citation, notes}).
    The first sheet whose first row names the Setting key and Value columns."""
    from community.register_import import RegisterError, _cell, _check_archive

    if not data:
        raise WorkbookError("Choose the workbook to upload.")
    if len(data) > MAX_BYTES:
        raise WorkbookError(f"The workbook must be {MAX_BYTES // 1_000_000} MB or smaller.")
    try:
        _check_archive(data, "a settings workbook")
    except RegisterError as exc:
        raise WorkbookError(str(exc)) from exc
    import openpyxl

    try:
        wb = openpyxl.load_workbook(
            io.BytesIO(data), read_only=True, data_only=True, keep_links=False, keep_vba=False
        )
    except Exception as exc:  # any damaged or unusual workbook
        raise WorkbookError("The workbook could not be read. Save it again as .xlsx.") from exc
    try:
        for ws in wb.worksheets[:MAX_SHEETS]:
            try:
                it = ws.iter_rows(values_only=True, max_col=MAX_COLUMNS)
                header = [_norm(v) for v in (next(it, ()) or ())]
            except Exception as exc:
                raise WorkbookError("The workbook could not be read.") from exc
            k, v = _find(header, KEY_HEADERS), _find(header, VALUE_HEADERS)
            if k is None or v is None:
                continue
            c, n = _find(header, CITATION_HEADERS), _find(header, NOTES_HEADERS)
            rows = []
            number = 1
            try:
                blank = 0
                for raw in it:
                    number += 1
                    cells = list(raw) + [None] * MAX_COLUMNS

                    def at(i, cells=cells):
                        return "" if i is None else _cell(cells[i], "")

                    key = at(k)
                    if not key:
                        # A sheet declaring a million rows is not walked to its
                        # end (0.103.0 review EXP-004).
                        blank += 1
                        if blank > MAX_BLANK_RUN:
                            break
                        continue
                    blank = 0
                    rows.append(
                        {
                            "row": number,
                            "key": key,
                            "value": at(v),
                            "citation": at(c),
                            "notes": at(n),
                        }
                    )
                    if len(rows) > MAX_ROWS:
                        raise WorkbookError("The workbook has too many rows.")
            except WorkbookError:
                raise
            except Exception as exc:
                raise WorkbookError("The workbook could not be read.") from exc
            return str(ws.title)[:60], rows
    finally:
        wb.close()
    raise WorkbookError(
        "No sheet has a header row with the columns Setting key and Value. Download the "
        "settings workbook to start from it."
    )


# --- Checking -------------------------------------------------------------------------------


def _bool_word(text: str) -> str:
    word = text.strip().lower()
    if word in ("yes", "true", "on", "1"):
        return "true"
    if word in ("no", "false", "off", "0"):
        return "false"
    return text


def check(data: bytes, *, actor) -> Check:
    """What an upload would do. Saves nothing."""
    _require(actor)
    sheet, raw_rows = read(data)
    return check_rows(raw_rows, sheet=sheet)


def check_rows(raw_rows: list[dict], *, sheet: str = "") -> Check:
    from community.models import GoverningRule
    from community.rule_input import to_stored
    from community.rules import (
        BOOL,
        LOWERED_LIMITS,
        REGISTRY,
        RETIRED,
        citation_problem,
        validate_value,
    )
    from community.services import FRESH_CHECK_RULES
    from core import rule_guard
    from core.text import single_line

    result = Check(sheet=sheet)
    recorded = {r.key: r for r in GoverningRule.objects.filter(key__in=list(REGISTRY))}
    seen: set[str] = set()
    # A "documents are silent" answer in this workbook (else the recorded one)
    # frees the settings it governs from needing a citation.
    gate_answers = {
        single_line(r.get("key", ""))[:80]: (r.get("value") or "").strip() for r in raw_rows
    }

    def silent_for(spec):
        from community.rules import SILENT_GATES

        for gate, (answer, group) in SILENT_GATES.items():
            if spec.group == group:
                if gate_answers.get(gate):
                    return gate_answers[gate] == answer
                cur = recorded.get(gate)
                return bool(cur and cur.value == answer)
        return None

    for raw in raw_rows:
        key = single_line(raw.get("key", ""))[:80]
        typed = (raw.get("value") or "").strip()
        citation = single_line(raw.get("citation") or "")
        notes = single_line(raw.get("notes") or "")[:500]
        spec = REGISTRY.get(key)
        row = Row(
            row=int(raw.get("row") or 0), key=key, citation=citation[:200], notes=notes, typed=typed
        )
        if spec is not None:
            row.label, row.group = spec.shown_label, spec.group
            current = recorded.get(key)
            row.current = _shown(spec, current.value if current else "") or (
                "Not set" if not current else "(blank)"
            )
            row.current_citation = (current.citation if current else "") or ""
        if typed == "":
            result.ignored_blank += 1
            continue
        if spec is None:
            row.reason = (
                "This setting is no longer used."
                if key in RETIRED
                else "No setting has this key: download a fresh workbook."
            )
            result.left_out.append(row)
            continue
        if key in seen:
            row.reason = "The setting is in the workbook more than once; the first row is used."
            result.left_out.append(row)
            continue
        seen.add(key)
        if key in OWN_PAGE:
            row.reason = OWN_PAGE[key]
            result.left_out.append(row)
            continue
        if key in FRESH_CHECK_RULES:
            row.reason = (
                "A privacy setting: change it on Community settings, which asks you to confirm "
                "it's you."
            )
            result.left_out.append(row)
            continue
        if len(citation) > 200:
            row.reason = "The citation is longer than 200 characters."
            result.left_out.append(row)
            continue
        try:
            if typed.lower() == BLANK_WORD:
                value = ""
            else:
                if spec.kind == BOOL:
                    typed = _bool_word(typed)
                raw = to_stored(spec, typed)
                old = recorded.get(key)
                # A value saved before its limit was lowered stays until it is changed (#796).
                kept = key in LOWERED_LIMITS and raw != "" and old is not None and old.value == raw
                value = raw if kept else validate_value(key, raw)
                if spec.kind == BOOL:
                    value = _bool_word(value)
        except ValueError as exc:
            row.reason = str(exc)
            result.left_out.append(row)
            continue
        problem = citation_problem(key, value, citation, silent=silent_for(spec))
        if problem:
            row.reason = problem
            result.left_out.append(row)
            continue
        row.value = value
        row.shown = _shown(spec, value) or "(blank)"
        current = recorded.get(key)
        if (
            current is not None
            and (current.value or "") == value
            and (current.citation or "").strip() == citation.strip()
            and (not notes or (current.notes or "").strip() == notes)
        ):
            result.unchanged += 1
            continue
        if value != "" and rule_guard.loosens(key, value):
            row.reason = (
                "Loosens a control: it waits for another board member or the notice period, "
                "as on Community settings."
            )
            result.waiting.append(row)
        else:
            result.changes.append(row)
    return result


# --- Preview to confirm ---------------------------------------------------------------------


def _recorded(keys) -> dict[str, list[str]]:
    """Key -> [value, citation] as recorded now (empty when never set)."""
    from community.models import GoverningRule

    return {
        key: [value, citation]
        for key, value, citation in GoverningRule.objects.filter(key__in=list(keys)).values_list(
            "key", "value", "citation"
        )
    }


def sign(result: Check, *, actor) -> str:
    """The preview as a signed token. 0.103 review EXP-003: it carries what
    each row's setting held when the preview was shown, and a one-time id, so
    a confirm leaves out a setting someone changed since and works once."""
    import secrets

    was = _recorded(r.key for r in result.to_save)
    payload = {
        "u": actor.pk,
        "n": secrets.token_urlsafe(16),
        "rows": [
            {
                "row": r.row,
                "key": r.key,
                "value": r.typed,
                "citation": r.citation,
                "notes": r.notes,
                "was": was.get(r.key, ["", ""]),
            }
            for r in result.to_save
        ],
        "sheet": result.sheet,
    }
    return signing.dumps(payload, salt=SIGN_SALT, compress=True)


def _nonce(token: str) -> str:
    try:
        payload = signing.loads(token or "", salt=SIGN_SALT, max_age=SIGN_MAX_AGE)
    except signing.BadSignature:
        return ""
    return str(payload.get("n") or "") if isinstance(payload, dict) else ""


def _preview_id(nonce: str) -> str:
    import hashlib

    return hashlib.sha256(f"rules_workbook:{nonce}".encode()).hexdigest()[:24]


def _claim(nonce: str) -> bool:
    """Mark a preview used; False when it was used already (EXP-003). The
    cache stops two presses at once; the import's own audit row (which
    carries the preview's id) is the record that lasts (0.104.0 review
    EXP-003: a culled cache entry never lets a preview be confirmed twice)."""
    from django.core.cache import cache

    if not nonce:
        return False
    if _confirmed_before(_preview_id(nonce)):
        return False
    return cache.add(f"rules_workbook:used:{nonce}", 1, timeout=SIGN_MAX_AGE + 60)


def _confirmed_before(preview: str) -> bool:
    from audit.models import AuditEvent

    return AuditEvent.objects.filter(
        action="community.rules_imported", metadata__preview=preview
    ).exists()


def _release(nonce: str) -> None:
    from django.core.cache import cache

    cache.delete(f"rules_workbook:used:{nonce}")


def unsign(token: str, *, actor) -> tuple[str, list[dict]]:
    try:
        payload = signing.loads(token or "", salt=SIGN_SALT, max_age=SIGN_MAX_AGE)
    except signing.SignatureExpired as exc:
        raise WorkbookError(
            "The preview is more than an hour old: upload the workbook again."
        ) from exc
    except signing.BadSignature as exc:
        raise WorkbookError("The preview could not be read: upload the workbook again.") from exc
    if not isinstance(payload, dict) or payload.get("u") != actor.pk:
        raise WorkbookError("The preview could not be read: upload the workbook again.")
    rows = payload.get("rows")
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise WorkbookError("The preview could not be read: upload the workbook again.")
    return str(payload.get("sheet") or ""), rows


# --- Saving ---------------------------------------------------------------------------------


def _recorded_notes(key: str) -> str:
    from community.models import GoverningRule

    return GoverningRule.objects.filter(key=key).values_list("notes", flat=True).first() or ""


def apply(token: str, *, actor, request=None) -> dict:
    """Save the previewed changes, checked again first. Returns counts."""
    _require(actor)
    sheet, rows = unsign(token, actor=actor)
    nonce = _nonce(token)
    if not nonce:
        raise WorkbookError("The preview has expired: upload the workbook again.")
    if not _claim(nonce):
        raise WorkbookError("This preview was already confirmed: upload the workbook again.")
    try:
        return _apply(sheet, rows, actor=actor, request=request, preview=_preview_id(nonce))
    except Exception:
        _release(nonce)  # nothing was saved: the same preview may be confirmed again
        raise


def _label(key: str) -> str:
    from community.rules import REGISTRY

    spec = REGISTRY.get(key)
    return spec.shown_label if spec else key


def _apply(sheet: str, rows: list[dict], *, actor, request=None, preview: str = "") -> dict:
    from community.models import GoverningRule
    from community.services import CommunityError, set_rule

    # EXP-003: a setting changed by anyone since the preview is left out, so
    # the confirm never overwrites what the preview did not show.
    now = _recorded(r.get("key") for r in rows if isinstance(r, dict))
    fresh, moved = [], []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        was = raw.get("was")
        if isinstance(was, list) and now.get(raw.get("key"), ["", ""]) != was:
            moved.append(raw)
        else:
            fresh.append(raw)
    result = check_rows(fresh, sheet=sheet)
    was_of = {r.get("key"): r.get("was") for r in fresh if isinstance(r.get("was"), list)}
    for raw in moved:
        result.left_out.append(
            Row(
                row=int(raw.get("row") or 0),
                key=str(raw.get("key") or ""),
                label=_label(str(raw.get("key") or "")),
                reason="Changed by someone since the preview: upload the workbook again.",
            )
        )
    saved = waiting = 0
    auto_post_note = ""
    with transaction.atomic():
        # The first charge date last: it may turn on automatic posting, a row of its own here.
        for row in sorted(result.to_save, key=lambda r: r.key == "golive.first_charge_on"):
            try:
                out = set_rule(
                    key=row.key,
                    value=row.value,
                    citation=row.citation,
                    # A blank Notes cell keeps the notes on record (the download
                    # leaves the column empty; 0.103.0 review BUG-004).
                    notes=row.notes or _recorded_notes(row.key),
                    # Checked again under the rule's lock (Aikido #34).
                    expected=was_of.get(row.key),
                    actor=actor,
                    request=request,
                )
            except CommunityError as exc:
                raise WorkbookError(f"{row.label}: {exc}") from exc
            if isinstance(out, GoverningRule):
                saved += 1
                auto_post_note = getattr(out, "auto_post_note", "") or auto_post_note
            else:
                waiting += 1
        record_event(
            "community.rules_imported",
            actor=actor,
            request=request,
            metadata={
                "saved": saved,
                "waiting": waiting,
                "left_out": len(result.left_out),
                "unchanged": result.unchanged,
                "changed_since_preview": len(moved),
                "preview": preview,
            },
        )
    return {
        "saved": saved,
        "waiting": waiting,
        "left_out": result.left_out,
        "unchanged": result.unchanged,
        "auto_post_note": auto_post_note,
    }
