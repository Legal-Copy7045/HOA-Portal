# Security review: HOA processing costs and the Cheapest badge (D-B076-COSTS), 0.76.0

Diff-scoped review (Opus), 2026-12-04. Scope: `git diff a3caffd 691fa03` (`claude/b076-processing-costs`): `payments/costs.py`, `payments/services.py` (`payment_options`), `payments/hub.py`, `community/rules.py`, `community/pa_law.py`, `community/setup.py`, `templates/payments/_make_payment.html`; and the 0.76.0 integration (`hub._pay_options`). Method: bounds in `validate_value`, who may change rules (`community.manage_rules`), every use of `hoa_cost_cents` and `cheapest`, the rounding arithmetic, the costs against the surcharge at the defaults.

## Findings

| ID | Severity | Finding | Resolution |
|---|---|---|---|
| PC-1 | low (legal, governance) | At the defaults (3% surcharge; credit cost 2.9% + $0.30 on the amount with surcharge) the shown "HOA costs" for a credit card is below the surcharge for payments above about $2,307.69 (e.g. $5,000.00: surcharge $150.00, HOA costs $149.65), right above the disclosure "The surcharge is not greater than our cost of accepting credit cards". A board that sets the credit cost below 3% sees it at any amount. Nothing is overcharged by this feature. | **Fixed, owner's decision** (2026-12-04, "Cap surcharge at cost (Recommended)"): `payments.services.surcharge` is now the largest whole-cent surcharge, up to the rule's 3%, that the real credit card cost on the amount charged covers (owner's second answer: "Real cost (Recommended)"), so it is never more than the "HOA costs" shown for that payment; every surcharge goes through it. At the defaults it is unchanged up to about $2,307.69 ($5,000.00: $149.64). Tests `payments/tests/test_surcharge_cap.py` (both sides of the boundary, $5,000, small unchanged, cost 0 means none, checkout and automatic payments agree with the quote, a sweep that the shown cost always covers the surcharge). |
| PC-2 | info | Clearing the percent or the fixed fee brings the default back, not zero (only the cap reads a blank as none). | Display surprise only; the board enters 0 for zero. Help text wording can say so; left as built with the other judgment calls for the owner to confirm. |

## Checked, no finding

- Bounds: percent at most 10% (basis points, digits only), fixed fee at most $10.00, cap at least 1 cent or blank; integer cents; negatives clamped; zero amount costs nothing; round half up correct; cap after the fixed fee.
- Who changes them: board only (`community.manage_rules`), enforced in `set_rule`, the wizard and settings; audited as `community.rule_changed`. Operational keys without a citation are the builder's call, for the owner to confirm.
- What payers are charged: unchanged; `checkout.start` never reads the costs.
- Cheapest: exactly one, on copies; unique `aria-describedby` ids.
- Escaping: integers through `|cents`, fixed strings, autoescape on, no `|safe`.
- Setup wizard: the keys are under online payments.
