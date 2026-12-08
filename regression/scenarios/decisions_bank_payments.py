"""Who does what in the bank and payment areas (B084): every persona decided for
every function the area adds to the matrix.

Each function maps every persona key (``personas.KEYS``) to one outcome:

* ``ALLOWED``: may do it; the scenario asserts the outcome (records, cents,
  audit, emails, PDFs).
* ``403`` or ``404``: refused with exactly that status (``core.policy.require``
  answers 403; a home or record outside the persona's scope is 404, D-scoping),
  and the scenario asserts that nothing happened.
* ``HIDDEN``: the page opens (it is the persona's own page) but shows nothing of
  the matter: another home's payment, saved bank or charges.
* ``n/a: <reason>``: not applicable, with the reason written down.

The codes were read from the views (``policy.require`` first, scoped querysets
after) and confirmed against the running pages by a probe of every persona on
every page of the area (2026-12-08). ``matrix.py`` takes each function's
``who`` from here, and ``test_area_bank_payments.py`` checks that every persona
is decided and that every decided persona has a scenario.
"""

from __future__ import annotations

from regression.scenarios.personas import BOARD, KEYS, LOGINS, OWNER_LOGINS

ALLOWED = "allowed"
HIDDEN = "hidden"
NO_LOGIN = (
    "n/a: no portal login, so never reaches these pages (anonymous refusal is "
    "auth.anonymous_refused)"
)
UNENROLLED = (
    "n/a: a login without a second factor reaches only enrollment (auth.unenrolled_only_enrolls)"
)
# Signed-in personas with a second factor: the ones a page can answer.
ACTIVE = tuple(k for k in LOGINS if k != "unenrolled")
STAFF = ("manager", "auditor", "sysadmin")
FINANCE = (*BOARD, "manager", "auditor")
# The joint home's people (the payment scenarios' home): owners on the deed and
# the account's household contacts.
JOINT_PAYERS = ("joint_a", "joint_b", "authorized")
JOINT_PEOPLE = (*JOINT_PAYERS, "view_only")
# People who see an account of their own on My account.
ACCOUNT_VIEWERS = (*OWNER_LOGINS, "authorized", "view_only")
# Owners of another home than the joint one (board and committee members own
# homes too).
OTHER_OWNERS = tuple(k for k in OWNER_LOGINS if k not in ("joint_a", "joint_b"))
# No payments.pay or ledger.view_own on any home: 403 on every owner payment page.
NO_PAY = ("manager", "auditor", "sysadmin", "former_owner", "tenant", "view_only")


def decide(*, na: str = "", **groups) -> dict[str, str]:
    """``allowed=(...)``, ``r403=(...)``, ``r404=(...)``, ``hidden=(...)``;
    every other active persona gets ``na`` (which must then be given)."""
    out: dict[str, str] = {}
    names = {"allowed": ALLOWED, "r403": "403", "r404": "404", "hidden": HIDDEN}
    for name, keys in groups.items():
        for key in keys:
            assert key not in out, f"{key} decided twice"
            out[key] = names[name]
    for key in KEYS:
        if key in out:
            continue
        if key == "unenrolled":
            out[key] = UNENROLLED
        elif key not in ACTIVE:
            out[key] = NO_LOGIN
        else:
            assert na, f"{key} is not decided"
            out[key] = na
    return out


def _rest(*taken: tuple[str, ...]) -> tuple[str, ...]:
    used = {k for group in taken for k in group}
    return tuple(k for k in ACTIVE if k not in used)


NOT_BOARD = _rest(BOARD)
NOT_FINANCE = _rest(FINANCE)
BOARD_AND_MANAGER = (*BOARD, "manager")

DECISIONS: dict[str, dict[str, str]] = {
    # --- Monthly assessment schedule (dues_schedule_055) --------------------------------
    "dues.schedule_typed": decide(allowed=BOARD, r403=NOT_BOARD),
    "dues.schedule_cancel": decide(allowed=BOARD, r403=NOT_BOARD),
    # The manager drafts budgets (budget.draft) but never adopts (budget.adopt): 403.
    "dues.schedule_budget": decide(allowed=BOARD, r403=NOT_BOARD),
    "dues.upcoming_installments": decide(
        allowed=ACCOUNT_VIEWERS,
        r403=("manager", "auditor", "sysadmin", "former_owner", "tenant"),
    ),
    # --- Capital contribution (capital_contribution_055) --------------------------------
    "capital_contribution.charge": decide(allowed=BOARD, r403=NOT_BOARD),
    "capital_contribution.exemption": decide(allowed=BOARD, r403=NOT_BOARD),
    # The sold home's page: the board and the manager see the seller's credit with a
    # refund link; the auditor reads the contributions but is offered no refund (no
    # disbursement.propose); nobody else opens another home's page.
    "capital_contribution.seller_credit": decide(
        allowed=BOARD_AND_MANAGER, hidden=("auditor",), r404=NOT_FINANCE
    ),
    # --- Finance overview, bank tiles, one money source -------------------------------
    "finance.overview": decide(allowed=FINANCE, r403=NOT_FINANCE),
    "finance.bank_tiles": decide(allowed=FINANCE, r403=NOT_FINANCE),
    "finance.one_money": decide(allowed=FINANCE, r403=NOT_FINANCE),
    # Owners' Budget and money: association totals for members and account viewers.
    "finance.one_money_owners": decide(
        allowed=(*ACCOUNT_VIEWERS, "manager", "auditor"),
        r403=("sysadmin", "former_owner", "tenant"),
    ),
    # --- Finance quick fixes (finance_quickfix_055) ---------------------------------------
    "finance.quickfix_owner_words": decide(
        allowed=ACCOUNT_VIEWERS,
        r403=("manager", "auditor", "sysadmin", "former_owner", "tenant"),
    ),
    "finance.quickfix_home_account": decide(allowed=FINANCE, r403=NOT_FINANCE),
    "finance.quickfix_deposits": decide(allowed=BOARD_AND_MANAGER, r403=_rest(BOARD_AND_MANAGER)),
    # The tax card needs tax.view (the board and the auditor): the manager's overview
    # has no tax card.
    "finance.quickfix_tax_card": decide(
        allowed=(*BOARD, "auditor"), hidden=("manager",), r403=NOT_FINANCE
    ),
    # --- Bank feed (bankfeeds, bank_connections_055, auto_match_checks_062) -------------
    "bank_feed.pages": decide(allowed=FINANCE, r403=NOT_FINANCE),
    "bank_feed.statement_import": decide(allowed=BOARD_AND_MANAGER, r403=_rest(BOARD_AND_MANAGER)),
    # The manager asks; a board member reverses.
    "bank_feed.reversal": decide(allowed=BOARD_AND_MANAGER, r403=_rest(BOARD_AND_MANAGER)),
    "bank_feed.matching": decide(allowed=BOARD_AND_MANAGER, r403=_rest(BOARD_AND_MANAGER)),
    # The board links accounts (bank_feed.connect); the manager syncs (bank_feed.sync).
    "bank_feed.simplefin": decide(allowed=BOARD_AND_MANAGER, r403=_rest(BOARD_AND_MANAGER)),
    "bank_feed.connections": decide(allowed=("sysadmin",), r403=_rest(("sysadmin",))),
    "bank_feed.auto_match_checks": decide(
        allowed=BOARD_AND_MANAGER,
        r403=_rest(BOARD_AND_MANAGER),
    ),
    # --- Paying online (bank_payments_owner_053, pay_panel_077, processing_costs_b076,
    # saved_bank_076, stripe_difference_close_070) -----------------------------------------
    "payments.bank_processing": decide(
        allowed=JOINT_PEOPLE,
        hidden=OTHER_OWNERS,
        r403=("manager", "auditor", "sysadmin", "former_owner", "tenant"),
    ),
    "payments.pay_panel": decide(
        allowed=ACCOUNT_VIEWERS,
        r403=("manager", "auditor", "sysadmin", "former_owner", "tenant"),
    ),
    "payments.processing_costs": decide(allowed=BOARD, r403=NOT_BOARD),
    "payments.cost_cards": decide(allowed=JOINT_PAYERS, r404=OTHER_OWNERS, r403=NO_PAY),
    # joint_a saves and pays from it; joint_b and the authorized contact (other payers)
    # may only remove it.
    "payments.saved_bank": decide(allowed=JOINT_PAYERS, r404=OTHER_OWNERS, r403=NO_PAY),
    "payments.stripe_differences": decide(allowed=BOARD_AND_MANAGER, r403=_rest(BOARD_AND_MANAGER)),
    # --- Settings that change what owners are told (variants) ----------------------------
    "payments.how_to_pay_variants": decide(
        allowed=("arrears_owner", "treasurer"),
        na=(
            "n/a: one home per setting is enough to show what each setting changes; who "
            "sees My account and who sends statements is walked in payments.pay_panel and "
            "statements.send"
        ),
    ),
    "payments.delivery_variants": decide(
        allowed=("arrears_owner", "paper_owner", "paper_no_login"),
        na=(
            "n/a: the delivery choice is each owner's: an email owner, a paper owner without "
            "a login and an owner on paper notices show both states; the treasurer sends "
            "(who may send is walked in statements.send)"
        ),
    ),
    "finance.bank_connection_variants": decide(
        allowed=("treasurer",),
        na=(
            "n/a: what a bank connection changes is the same for every finance reader; "
            "who reads the tiles is walked in finance.bank_tiles"
        ),
    ),
}


def who(function: str) -> tuple[str, ...]:
    """The personas a function's scenarios exercise (allowed, refused or hidden)."""
    return tuple(k for k, v in DECISIONS[function].items() if not v.startswith("n/a"))


def with_outcome(function: str, outcome: str) -> list[str]:
    return [k for k, v in DECISIONS[function].items() if v == outcome]


# The core.policy actions each function's scenarios exercise (matrix.DECISIONS'
# ``permissions``: the mutation check grants each to a refused persona and takes it
# from an allowed one). Variant functions walk one persona per setting and name none.
PERMISSIONS: dict[str, tuple[str, ...]] = {
    "dues.schedule_typed": ("community.manage_rules",),
    "dues.schedule_cancel": ("community.manage_rules",),
    "dues.schedule_budget": ("budget.adopt",),
    "dues.upcoming_installments": ("ledger.view_own",),
    "capital_contribution.charge": ("ownership.manage",),
    "capital_contribution.exemption": ("capital_contribution.decide",),
    "capital_contribution.seller_credit": ("disbursement.propose",),
    "finance.overview": ("finance.view",),
    "finance.bank_tiles": ("finance.view",),
    "finance.one_money": ("books.view", "accounting.manage"),
    "finance.one_money_owners": ("budget.view_owner",),
    "finance.quickfix_owner_words": ("ledger.view_own",),
    "finance.quickfix_home_account": ("finance.view",),
    "finance.quickfix_deposits": ("accounting.manage",),
    "finance.quickfix_tax_card": ("tax.view",),
    "bank_feed.pages": ("bank_feed.view",),
    "bank_feed.statement_import": ("bank_feed.import",),
    "bank_feed.reversal": ("bank_feed.reverse_import", "bank_feed.request_reversal"),
    "bank_feed.matching": ("bank_feed.match",),
    "bank_feed.simplefin": ("bank_feed.connect", "bank_feed.sync"),
    "bank_feed.connections": ("bank_feed.manage_connections",),
    "bank_feed.auto_match_checks": ("books.code",),
    "payments.bank_processing": ("ledger.view_own",),
    "payments.pay_panel": ("ledger.view_own",),
    "payments.processing_costs": ("community.manage_rules",),
    "payments.cost_cards": ("payments.pay",),
    "payments.saved_bank": ("payments.pay",),
    "payments.stripe_differences": ("payments.difference_propose", "payments.difference_confirm"),
    "payments.how_to_pay_variants": (),
    "payments.delivery_variants": (),
    "finance.bank_connection_variants": (),
}


def refused(function: str) -> tuple[str, ...]:
    """The walked personas whose outcome is a refusal or "it does not reach them"
    (403, 404 or hidden): matrix.Decision's ``refused``."""
    return tuple(k for k, v in DECISIONS[function].items() if v in ("403", "404", HIDDEN))


def na(function: str) -> str:
    """Why the personas not walked are not applicable, one line per reason."""
    reasons: dict[str, list[str]] = {}
    for key, outcome in DECISIONS[function].items():
        if outcome.startswith("n/a: "):
            reasons.setdefault(outcome[5:], []).append(key)
    return "; ".join(f"{', '.join(keys)}: {why}" for why, keys in reasons.items())


# Mutants reviewed as unkillable by design, as {function: ((mutant label, reason),)}.
_CARDS_BY_GROUP = (
    "the Finance overview picks its cards by the reader's role groups "
    "(PERMISSIONS[card.permission] & groups, ledger/finance_overview.py), not through "
    "policy._check, so a one-person mutant of tax.view never reaches the card; the group "
    "rule is checked by the manager's scenario (no tax card) and the board's (the card)"
)
EQUIVALENT: dict[str, tuple[tuple[str, str], ...]] = {
    "finance.quickfix_tax_card": (
        ("grant:tax.view:arc_reviewer", _CARDS_BY_GROUP),
        ("revoke:tax.view:president", _CARDS_BY_GROUP),
    ),
}

# Mutants to make instead of the default persona, as (kind, action, persona): a page with an
# earlier gate (bank_feed.view, books.view, capital_contribution.view, budget.draft, finance.view)
# refuses the default choice (arc_reviewer) before the permission under test is read, so the
# grant goes to a refused persona who passes that gate (the auditor or the manager), and the
# revoke to the persona who takes the step in the scenarios.
TARGETS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "dues.schedule_budget": (
        ("grant", "budget.adopt", "manager"),
        ("revoke", "budget.adopt", "president"),
    ),
    "capital_contribution.exemption": (
        ("grant", "capital_contribution.decide", "manager"),
        ("revoke", "capital_contribution.decide", "president"),
    ),
    "capital_contribution.seller_credit": (
        ("grant", "disbursement.propose", "auditor"),
        ("revoke", "disbursement.propose", "president"),
    ),
    "finance.one_money": (
        ("grant", "accounting.manage", "auditor"),
        ("revoke", "accounting.manage", "president"),
    ),
    "finance.quickfix_deposits": (
        ("grant", "accounting.manage", "auditor"),
        ("revoke", "accounting.manage", "president"),
    ),
    # lot_ledger lets in finance.view OR ledger.manage: the auditor holds only finance.view.
    "finance.quickfix_home_account": (
        ("grant", "finance.view", "arc_reviewer"),
        ("revoke", "finance.view", "auditor"),
    ),
    "bank_feed.reversal": (
        ("grant", "bank_feed.reverse_import", "auditor"),
        ("revoke", "bank_feed.reverse_import", "president"),
        ("grant", "bank_feed.request_reversal", "auditor"),
        ("revoke", "bank_feed.request_reversal", "manager"),
    ),
    "bank_feed.simplefin": (
        ("grant", "bank_feed.sync", "auditor"),
        ("revoke", "bank_feed.sync", "president"),
    ),
    "bank_feed.auto_match_checks": (
        ("grant", "books.code", "auditor"),
        ("revoke", "books.code", "president"),
    ),
}
