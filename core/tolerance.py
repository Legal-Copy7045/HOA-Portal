"""How far an amount may be from the expected one (owner 2026-12-24: "if within
x% or y$"): a percentage, an amount, or both, when the smaller one counts.
Shared by every automation that compares an amount with an expected one."""

from __future__ import annotations

from dataclasses import dataclass

from core.money import format_cents


@dataclass(frozen=True)
class Tolerance:
    """``percent``: whole percent of the expected amount; ``cents``: an amount.
    Neither: only the exact amount."""

    percent: int | None = None
    cents: int | None = None

    def __post_init__(self):
        if any(v is not None and v < 0 for v in (self.percent, self.cents)):
            raise ValueError("A tolerance can't be negative.")

    def room(self, expected_cents: int) -> int:
        """The most an amount may differ, up or down, in cents."""
        rooms = []
        if self.percent is not None:
            rooms.append(expected_cents * self.percent // 100)  # rounded down
        if self.cents is not None:
            rooms.append(self.cents)
        return min(rooms, default=0)

    def allows(self, expected_cents: int, actual_cents: int) -> bool:
        return abs(actual_cents - expected_cents) <= self.room(expected_cents)

    def most(self, expected_cents: int) -> int:
        """The largest amount it lets through."""
        return expected_cents + self.room(expected_cents)

    def words(self) -> str:
        """ "within 5% or $20.00, whichever is less" """
        parts = []
        if self.percent is not None:
            parts.append(f"{self.percent}%")
        if self.cents is not None:
            parts.append(format_cents(self.cents))
        if not parts:
            return "exactly"
        return f"within {' or '.join(parts)}" + (", whichever is less" if len(parts) == 2 else "")
