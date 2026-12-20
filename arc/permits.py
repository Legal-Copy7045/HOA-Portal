"""Township permit rules for ARC requests (0.73.0; a requirement since D172).

The board says, per kind of project, whether the township asks for a permit:
not needed, always needed, or needed above a size (for example a shed over a
number of square feet). Nothing is guessed: a kind with no rule set gives no
finding. A kind whose rule says a permit is needed (a size rule with the size
not given counts as needed until it is given) is a requirement: the committee
may give full approval only with the permit on file (arc.services.decide),
and approves pending the permit until then (D119).

"Sometimes needed" (0.81.0, owner 2026-12-06) is advice only: the owner is
told to check with the township for their project, and the committee sees
that the owner was told. It is never a requirement and never blocks a full
approval ("we're not the township police").
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

NONE = "none"
ALWAYS = "always"
SOMETIMES = "sometimes"
ABOVE_SIZE = "above_size"

RULE_CHOICES = [
    ("", "Not set yet (no hint is shown)"),
    (NONE, "Not needed"),
    (ALWAYS, "Always needed"),
    (SOMETIMES, "Sometimes needed: check with the township for your project"),
    (ABOVE_SIZE, "Needed above a size"),
]
RULES = {code for code, _label in RULE_CHOICES if code}

# What the size is measured in; plain words for owners.
UNIT_CHOICES = [
    ("sq ft", "square feet"),
    ("ft", "feet (height or length)"),
    ("linear ft", "linear feet"),
    ("in", "inches"),
]
UNITS = {code for code, _label in UNIT_CHOICES}

MAX_SIZE = Decimal("999999")


CENT = Decimal("0.01")

CHECK_SENTENCE = "Check with the township for your specific project."


def parse_size(value, *, exact: bool = False) -> Decimal | None:
    """A positive size from what was typed or stored, to two decimals (never
    below 0.01), else None. ``exact`` refuses more than two decimals instead
    of rounding (a board's limit must be stored as it was typed)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        size = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    if not size.is_finite() or size <= 0 or size > MAX_SIZE:
        return None
    rounded = size.quantize(CENT)
    if rounded < CENT or (exact and rounded != size):
        return None
    return rounded


def show_number(value) -> str:
    """144.00 as "144", 12.50 as "12.5"."""
    number = Decimal(str(value))
    text = format(number.normalize(), "f")
    return text if "." not in text else text.rstrip("0").rstrip(".")


@dataclass(frozen=True)
class Finding:
    name: str
    status: str  # "needed", "maybe" (size not given), "check" (advice only), "not_needed"
    phrase: str  # "Fence" or "Shed (over 144 sq ft)"
    note: str = ""
    citation: str = ""


@dataclass
class Summary:
    needed: list[Finding] = field(default_factory=list)
    maybe: list[Finding] = field(default_factory=list)
    # Advice only (SOMETIMES): never required, never blocks a full approval.
    check: list[Finding] = field(default_factory=list)
    not_needed: list[Finding] = field(default_factory=list)

    @property
    def likely(self) -> bool:
        return bool(self.needed)

    @property
    def flagged(self) -> bool:
        return bool(self.needed or self.maybe)

    @property
    def likely_text(self) -> str:
        return "; ".join(f.phrase for f in self.needed)

    @property
    def maybe_text(self) -> str:
        return "; ".join(f.phrase for f in self.maybe)

    @property
    def check_text(self) -> str:
        return "; ".join(f.phrase for f in self.check)

    @property
    def check_names(self) -> list[str]:
        return [f.name for f in self.check]

    @property
    def advice_text(self) -> str:
        """What the owner reads for the "sometimes needed" kinds (advice only)."""
        if not self.check:
            return ""
        return (
            f"A township permit is sometimes needed for {join_names(self.check_names)}. "
            f"{CHECK_SENTENCE}"
        )

    @property
    def notes(self) -> list[tuple[str, str]]:
        """(kind, board's note) for the kinds that raise the hint."""
        return [(f.name, f.note) for f in (*self.needed, *self.maybe) if f.note]

    @property
    def check_notes(self) -> list[tuple[str, str]]:
        """(kind, board's note) for the advice-only kinds."""
        return [(f.name, f.note) for f in self.check if f.note]

    @property
    def required(self) -> list[Finding]:
        """The kinds the board requires a permit for: needed, or a size rule
        with no size given yet."""
        return [*self.needed, *self.maybe]

    @property
    def required_names(self) -> list[str]:
        return [f.name for f in self.required]

    @property
    def requirement_text(self) -> str:
        return requirement_sentence(self.required_names)

    @property
    def short(self) -> str:
        """One line for lists and mail: "Permit likely: Fence; Shed (over 144 sq ft)".
        The advice-only kinds show only when nothing is needed or may be."""
        if self.needed:
            return f"Permit likely: {self.likely_text}"
        if self.maybe:
            return f"Permit may be needed: {self.maybe_text}"
        if self.check:
            return f"Check with the township: {self.check_text}"
        return ""


def join_names(names) -> str:
    """ "Fence", "Fence and Shed", "Fence, Shed and Deck"."""
    names = list(names)
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def requirement_sentence(names) -> str:
    """What the owner reads when the board requires a permit (owner 2026-12-04)."""
    return (
        f"The board requires a township permit for {join_names(names)} before it can give "
        "full approval. Upload it here when you have it; until then the committee can only "
        "approve pending the permit."
    )


def threshold_text(rule) -> str:
    return f"{show_number(rule.permit_threshold)} {rule.permit_unit}".strip()


def rule_sentence(rule) -> str:
    """What the board's rule says, for the form's help text. Empty if unset."""
    if rule.permit_rule == NONE:
        text = "A township permit is not needed."
    elif rule.permit_rule == ALWAYS:
        text = "A township permit is needed."
    elif rule.permit_rule == SOMETIMES:
        text = f"A township permit is sometimes needed. {CHECK_SENTENCE}"
    elif rule.permit_rule == ABOVE_SIZE and rule.permit_threshold:
        text = f"A township permit is needed above {threshold_text(rule)}."
    else:
        return ""
    return f"{text} {rule.permit_note}".strip() if rule.permit_note else text


def assess(rule, size) -> Finding | None:
    """The hint for one kind of project. ``size`` is what the owner gave (a
    number or None). Exactly at the limit is not above it."""
    kind = rule.permit_rule
    note, cite = rule.permit_note or "", rule.permit_citation or ""
    if kind == NONE:
        return Finding(rule.name, "not_needed", rule.name, note, cite)
    if kind == ALWAYS:
        return Finding(rule.name, "needed", rule.name, note, cite)
    if kind == SOMETIMES:
        return Finding(rule.name, "check", rule.name, note, cite)
    if kind == ABOVE_SIZE and rule.permit_threshold:
        limit = threshold_text(rule)
        parsed = parse_size(size)
        if parsed is None:
            return Finding(
                rule.name, "maybe", f"{rule.name} (over {limit}; size not given)", note, cite
            )
        if parsed > Decimal(str(rule.permit_threshold)):
            return Finding(rule.name, "needed", f"{rule.name} (over {limit})", note, cite)
        return Finding(rule.name, "not_needed", rule.name, note, cite)
    return None  # no rule set: no hint


def summarize(type_names, sizes, rules_by_name) -> Summary:
    summary = Summary()
    sizes = sizes if isinstance(sizes, dict) else {}
    for name in type_names:
        rule = rules_by_name.get(name)
        if rule is None:
            continue
        found = assess(rule, sizes.get(name))
        if found is None:
            continue
        getattr(
            summary,
            {"needed": "needed", "maybe": "maybe", "check": "check"}.get(
                found.status, "not_needed"
            ),
        ).append(found)
    return summary
