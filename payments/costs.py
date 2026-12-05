"""What each way of paying costs the association to process (owner
2026-12-04, D-B076-COSTS): a percent of the amount charged plus a fixed fee,
with an optional cap, per method (bank account, debit card, credit card).

Shown under each Pay button on the One-time payment cards as "HOA costs:
$0.32" only when rule ``payments.show_processing_costs`` is on; the cheapest
option for the payer is badged whether or not the costs are shown. Nothing
here changes what a payer is charged: the credit card surcharge stays as
``payments.services.surcharge``. Integer cents; the percent is stored in
hundredths of a percent (basis points); rounded half up to the cent."""

from __future__ import annotations

from community.rules import recorded_blank, rule

BANK, DEBIT, CREDIT = "bank", "debit", "credit"
METHODS = (BANK, DEBIT, CREDIT)
SHOW_RULE = "payments.show_processing_costs"


def percent_key(method: str) -> str:
    return f"payments.cost_{method}_bp"


def fixed_key(method: str) -> str:
    return f"payments.cost_{method}_fixed_cents"


def cap_key(method: str) -> str:
    return f"payments.cost_{method}_cap_cents"


def calculate(amount_cents: int, *, bp: int, fixed_cents: int, cap_cents: int | None) -> int:
    """Percent of ``amount_cents`` (rounded half up to the cent) plus the
    fixed fee, no more than the cap when there is one. Nothing to process
    (zero or less) costs nothing."""
    if amount_cents <= 0:
        return 0
    bp, fixed_cents = max(int(bp or 0), 0), max(int(fixed_cents or 0), 0)
    cost = (2 * amount_cents * bp + 10_000) // 20_000 + fixed_cents
    if cap_cents:
        cost = min(cost, int(cap_cents))
    return cost


def schedule(method: str) -> tuple[int, int, int | None]:
    """(basis points, fixed cents, cap cents or None) for ``method``. A cap
    recorded as blank means no cap, even where the default has one."""
    if method not in METHODS:
        raise ValueError("Unknown payment method.")
    cap = None if recorded_blank(cap_key(method)) else rule(cap_key(method))
    return int(rule(percent_key(method)) or 0), int(rule(fixed_key(method)) or 0), cap or None


def cost(amount_cents: int, method: str) -> int:
    """The association's cost to process a charge of ``amount_cents``."""
    bp, fixed, cap = schedule(method)
    return calculate(amount_cents, bp=bp, fixed_cents=fixed, cap_cents=cap)


def shown() -> bool:
    """Whether payers see the association's costs (default off)."""
    return bool(rule(SHOW_RULE))


def cheapest(options: list[dict]) -> str:
    """The method of the cheapest option for the payer: the lowest total,
    then the lowest cost to the association, then the order given (bank
    first). Exactly one."""
    best = min(
        enumerate(options),
        key=lambda pair: (pair[1]["total_cents"], pair[1]["hoa_cost_cents"], pair[0]),
    )
    return best[1]["method"]
