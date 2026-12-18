# Security review: release 0.136.0 (`v0.134.0..claude/project-thread-avacuy`)

Release 0.136.0 (owner 2026-12-18): Acorn's personal touch (folded PR 226, D-ACORN-WELCOME and D-ASSISTANT-CONTEXT): a personal, rotating welcome that carries the careful text, nothing under the Ask box, the iPhone keyboard fix, answers that fit the question (own records first for a personal question, the documents first for a general one), word-for-word quotes (the library keeps passages verbatim and scrubs them only on the way to the AI), new own-record answers (payment method, statement delivery, my home) and Acorn's own voice. The branch had its own review (clean) and an early Aikido round. Three fresh, read-only reviewers (bugs, claims, exposure), full audit (52 claims), bandit clean, pip-audit clean. The 0.135.0 startup-costs changes merged in from main had their own release review (`release-01350.md`).

**Counts:** high 0, medium 0, low 1 (found by two reviewers, fixed), info 2 (1 fixed, 1 accepted). Claims: 52 of 52 held.

## Fixed (this review)

- BUG-001 / EXP-001 (low): "What's my payment method?" called a bank another payer of the home saved "your bank account", and the autopay line called the account's method "your" card. `payments.services.payment_method_summary` now carries whose the saved bank is (`saved_whose`: mine, mine but not usable now, another payer's) and Acorn words it as the Pay panel does; the autopay line says "the ... on file". Tests `test_the_saved_bank_says_whose_it_is`, `test_my_payment_method_answers_the_question_not_the_balance`.
- BUG-002 (info): the "What the budget sets" card looked only at next January for a dues change. It now shows the next scheduled change whatever month it starts (`ledger.dues.next_change`). Test `test_the_budget_card_shows_the_next_change_whatever_month`.

## Accepted

- EXP-002 (info): own-record lines (a card's kind and last four digits, the home's address) can now be part of a conversation the person sends to the board. The include box is unticked, the person previews exactly what is sent and sends it themselves, and only last four digits ever appear.

## Aikido (PR 226, early round, by the building thread)

- Medium, fixed: the budget figure was shown while the owner budget feature was off (`features.enabled("owner_budget")` check + test).
- Medium, answered (not real): "statement delivery always says mail": owners read their own profile (`ContactProfile.scope_person_path = "person"`), proved with an unmocked test.
