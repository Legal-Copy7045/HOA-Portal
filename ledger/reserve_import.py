"""Reserve study import (0.55): Reserve plan → Import a reserve study.

A reserve study's component list, typed into the CSV template the page
offers (name, category, quantity, replacement cost, useful life, years left,
year last replaced, notes), is uploaded by a board member or the manager. The
portal keeps only the parsed rows, never the file (nothing is stored to scan
or serve), and shows the difference against the plan: components to add,
components whose figures change (matched by name), unchanged ones, and the
plan's components the study does not list (left as they are; archive them
by hand if the study dropped them). Applying it is the board's decision
(``reserves.manage``, the same as editing a component by hand, D111): every
change goes through ``reserve_plan.save_component``, so each component keeps
its history and the change is audited. A preview can also be discarded.
Imports and their decisions are append-only.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field

from django.db import transaction
from django.utils import timezone

from audit import actions as audit_actions
from audit.services import record_event
from core.lists import safe_cell
from core.locks import lock
from core.money import format_cents, parse_cents
from core.policy import require
from ledger import reserve_plan
from ledger.models import ReserveCategory, ReserveComponent
from ledger.models_finextras import ReserveStudyImport, ReserveStudyImportDecision

MAX_BYTES = 256 * 1024
MAX_ROWS = 300
HEADER = [
    "name",
    "category",
    "quantity",
    "replacement_cost",
    "useful_life_years",
    "remaining_life_years",
    "last_replaced_year",
    "notes",
]
EXAMPLE = [
    ["Main road asphalt overlay", "roads", "4,200 sq yd", "185000.00", "20", "8", "", ""],
    ["Entrance sign", "signs", "1", "6500.00", "25", "", "2012", "Example row: replace"],
]
FIELD_LABELS = {
    "name": "Name",
    "category": "Category",
    "quantity": "Quantity",
    "replacement_cost_cents": "Replacement cost",
    "useful_life_years": "Useful life (years)",
    "remaining_life_years": "Years left",
    "last_replaced_year": "Last replaced",
    "notes": "Notes",
}

for _name, _text, _fields in (
    ("reserves.study_uploaded", "Reserve study uploaded for preview", ("import_id", "rows")),
    (
        "reserves.study_decided",
        "Reserve study import applied or discarded",
        ("import_id", "outcome", "added", "changed"),
    ),
):
    audit_actions.register(audit_actions.ActionSpec(_name, _text, frozenset(_fields)))


class ReserveImportError(ValueError):
    """A refusal with a message safe to show."""


# --- The template and parsing --------------------------------------------------------------------


def template_csv() -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(HEADER)
    for row in EXAMPLE:
        writer.writerow([safe_cell(x) for x in row])
    return buf.getvalue().encode()


_CATEGORIES = {
    **{v.casefold(): v for v in ReserveCategory.values},
    **{label.casefold(): v for v, label in ReserveCategory.choices},
}


def _int(text: str, what: str) -> int | None:
    text = (text or "").strip().replace(",", "")
    if not text:
        return None
    try:
        value = int(text)
    except ValueError as exc:
        raise ReserveImportError(f"{what} is a whole number of years.") from exc
    return value


def _row(raw: dict) -> dict:
    """One CSV row as ``save_component`` fields; raises with the reason."""
    name = " ".join((raw.get("name") or "").split())
    category = _CATEGORIES.get(" ".join((raw.get("category") or "").split()).casefold())
    if category is None:
        raise ReserveImportError(
            "choose a category: " + ", ".join(ReserveCategory.values) + " (or its full name)"
        )
    cost_text = (raw.get("replacement_cost") or "").replace("$", "").replace(",", "").strip()
    try:
        cost = parse_cents(cost_text)
    except ValueError as exc:
        raise ReserveImportError("replacement cost in dollars, e.g. 18500.00") from exc
    fields = {
        "name": name,
        "category": category,
        "quantity": (raw.get("quantity") or "").strip(),
        "replacement_cost_cents": cost,
        "useful_life_years": _int(raw.get("useful_life_years"), "Useful life"),
        "remaining_life_years": _int(raw.get("remaining_life_years"), "Years left"),
        "last_replaced_year": _int(raw.get("last_replaced_year"), "Last replaced"),
        "notes": (raw.get("notes") or "").strip()[:1000],
    }
    try:
        reserve_plan._check_component({**fields, "active": True})
    except reserve_plan.ReserveError as exc:
        raise ReserveImportError(str(exc)) from exc
    return fields


def parse(data: bytes) -> list[dict]:
    if not data:
        raise ReserveImportError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise ReserveImportError("The file is too large for a component list (256 KB at most).")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ReserveImportError("Save the list as CSV (UTF-8) from the template.") from exc
    reader = csv.DictReader(io.StringIO(text))
    header = [(h or "").strip().casefold() for h in (reader.fieldnames or [])]
    missing = [h for h in HEADER[:5] if h not in header]
    if missing:
        raise ReserveImportError(
            "The file needs the template's columns; missing: " + ", ".join(missing) + "."
        )
    reader.fieldnames = header
    rows, errors, names = [], [], set()
    for n, raw in enumerate(reader, start=2):
        if not any((v or "").strip() for v in raw.values() if isinstance(v, str)):
            continue
        if len(rows) >= MAX_ROWS:
            raise ReserveImportError(f"At most {MAX_ROWS} components in one file.")
        try:
            fields = _row(raw)
        except ReserveImportError as exc:
            errors.append(f"Row {n}: {exc}")
            continue
        key = fields["name"].casefold()
        if key in names:
            errors.append(f"Row {n}: {fields['name']} is listed twice.")
            continue
        names.add(key)
        rows.append(fields)
    if errors:
        more = f" (and {len(errors) - 10} more)" if len(errors) > 10 else ""
        raise ReserveImportError("Nothing imported. " + " ".join(errors[:10]) + more)
    if not rows:
        raise ReserveImportError("The file lists no components.")
    return rows


def upload(*, data: bytes, study_name: str, actor, request=None) -> ReserveStudyImport:
    require(actor, "reserves.import")
    study_name = " ".join((study_name or "").split())[:160]
    if len(study_name) < 3:
        raise ReserveImportError("Name the study (who prepared it and its date).")
    rows = parse(data)
    study = ReserveStudyImport.objects.create(study_name=study_name, rows=rows, uploaded_by=actor)
    record_event(
        "reserves.study_uploaded",
        actor=actor,
        request=request,
        target=study,
        metadata={"import_id": study.pk, "rows": len(rows)},
    )
    return study


# --- The difference ------------------------------------------------------------------------------


def _years_left(c: ReserveComponent) -> int | None:
    """Years left as of this year (the stated figure ages, BUG-007)."""
    if c.remaining_life_years is None:
        return None
    this_year = timezone.localdate().year
    return max(c.remaining_life_years - (this_year - (c.remaining_life_as_of or this_year)), 0)


def _shown(key: str, value) -> str:
    if value is None or value == "":
        return "-"
    if key == "replacement_cost_cents":
        return format_cents(value)
    if key == "category":
        return ReserveCategory(value).label
    return str(value)


@dataclass
class Diff:
    add: list[dict] = field(default_factory=list)
    change: list[tuple[ReserveComponent, dict, list[tuple[str, str, str]]]] = field(
        default_factory=list
    )
    same: list[ReserveComponent] = field(default_factory=list)
    not_in_study: list[ReserveComponent] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.add and not self.change


def diff(study: ReserveStudyImport) -> Diff:
    existing = {c.name.casefold(): c for c in reserve_plan.listed_components()}
    out = Diff()
    seen = set()
    for row in study.rows:
        c = existing.get(row["name"].casefold())
        if c is None:
            out.add.append(row)
            continue
        seen.add(c.pk)
        current = {
            "name": c.name,
            "category": c.category,
            "quantity": c.quantity,
            "replacement_cost_cents": c.replacement_cost_cents,
            "useful_life_years": c.useful_life_years,
            "remaining_life_years": _years_left(c),
            "last_replaced_year": c.last_replaced_year,
            "notes": c.notes,
        }
        changes = []
        for key, label in FIELD_LABELS.items():
            new = row.get(key)
            if key == "notes" and not new:
                continue  # a blank note in the study keeps the board's note
            if key == "quantity" and not new:
                continue
            if (new or None) != (current[key] or None):
                changes.append((label, _shown(key, current[key]), _shown(key, new)))
        if changes:
            out.change.append((c, row, changes))
        else:
            out.same.append(c)
    out.not_in_study = [c for c in existing.values() if c.pk not in seen]
    return out


# --- Deciding ------------------------------------------------------------------------------------


def decided(study: ReserveStudyImport) -> bool:
    return ReserveStudyImportDecision.objects.filter(study_id=study.pk).exists()


def _decide(study, outcome, actor, request, *, added=0, changed=0):
    if ReserveStudyImportDecision.objects.filter(study_id=study.pk).exists():
        raise ReserveImportError("This import is already applied or discarded.")
    decision = ReserveStudyImportDecision.objects.create(
        study=study, outcome=outcome, added=added, changed=changed, decided_by=actor
    )
    record_event(
        "reserves.study_decided",
        actor=actor,
        request=request,
        target=study,
        metadata={"import_id": study.pk, "outcome": outcome, "added": added, "changed": changed},
    )
    return decision


def apply(study: ReserveStudyImport, *, actor, request=None) -> ReserveStudyImportDecision:
    """A board member applies the difference as it stands now."""
    require(actor, "reserves.manage")
    with transaction.atomic():
        # Append-only: an advisory lock, never a row lock (core.locks).
        lock(ReserveStudyImport, study.pk)
        if decided(study):
            raise ReserveImportError("This import is already applied or discarded.")
        d = diff(study)
        try:
            for row in d.add:
                reserve_plan.save_component(None, actor=actor, request=request, active=True, **row)
            for component, row, _changes in d.change:
                values = dict(row)
                if not values.get("notes"):
                    values["notes"] = component.notes
                if not values.get("quantity"):
                    values["quantity"] = component.quantity
                reserve_plan.save_component(
                    component, actor=actor, request=request, active=component.active, **values
                )
        except reserve_plan.ReserveError as exc:
            raise ReserveImportError(str(exc)) from exc
        return _decide(
            study,
            ReserveStudyImportDecision.APPLIED,
            actor,
            request,
            added=len(d.add),
            changed=len(d.change),
        )


def discard(study: ReserveStudyImport, *, actor, request=None) -> ReserveStudyImportDecision:
    require(actor, "reserves.import")
    with transaction.atomic():
        lock(ReserveStudyImport, study.pk)
        return _decide(study, ReserveStudyImportDecision.DISCARDED, actor, request)


def board_items(user) -> list:
    """A previewed study waiting for a board member to apply or discard."""
    from django.urls import reverse

    from core.my_items import Item
    from core.policy import can

    if not can(user, "reserves.manage"):
        return []
    out = []
    for study in ReserveStudyImport.objects.filter(decision__isnull=True).order_by("uploaded_at"):
        link = reverse("reserve_import_detail", args=[study.pk])
        out.append(
            Item(
                "Finance overview",
                "Review the reserve study import",
                f"{len(study.rows)} components uploaded {study.uploaded_at:%b %-d}: apply them "
                "to the reserve plan or discard the import.",
                link,
                "info",
            )
        )
    return out
