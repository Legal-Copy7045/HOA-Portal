# Security review: release 0.130.0 (`v0.129.0..claude/project-thread-g80vuc`)

Release 0.130.0 (owner 2026-12-17/18): the AI help assistant (folded PR 211: D-ASSISTANT, D-ASSISTANT-SYNONYMS, D-AI-USAGE; core 0048, community 0055-0057) and closing checks exempt from the check payment fee (folded PR 212). The assistant had its own diff-scoped review while it was built (`help-assistant-20261217.md`, at 907f252b: 7 medium and 9 low, fixed). This release review covers what changed after that (learned synonyms, the early Aikido fixes, whole-suite guard changes), PR 212 and the merges, and how they fit together. Three fresh, read-only reviewers that had not written the code (bugs, claims, exposure). bandit clean.

**Counts:** high 0, medium 0, low 8 (all fixed), info 3 (2 fixed, 1 noted). All 52 security claims hold; the CHANGELOG claim "kept to the day only" did not until SEC-001 was fixed.

## Findings (all fixed in place, owner 2026-12-17: fix what the reviews find tonight)

- BUG-001 / EXP-003 (low): the daily synonym task sent words to the AI after the board switched the assistant off. `learn_synonyms` now returns at once while the feature is off. Test `test_no_learning_while_the_assistant_is_switched_off`.
- EXP-001 (low): synonym learning sent words of unanswered questions that never otherwise reached the AI; only register names were filtered. A word written with a capital anywhere in the question (possibly a name the register doesn't hold) is no longer sent; the residual (a rare lower-case word alone) is written in D-ASSISTANT-SYNONYMS. Test `test_a_word_written_with_a_capital_is_never_sent_for_synonyms`.
- EXP-002 / BUG-005 (low): tried words that matched nothing were kept forever, past `assistant.keep_days`, where the board couldn't see them. `purge()` now deletes them after `keep_days`. Test `test_words_that_matched_nothing_go_with_the_questions`.
- SEC-001 (low): `AssistantUse` kept the login and the exact moment of each question, so the day's uses and questions could be paired by time and id order from the database. It is now one counter per person per day (community 0057: `count`, unique per user and day start). Test `test_a_persons_count_is_one_row_a_day_with_no_time`.
- EXP-004 (low): the closing-check exemption keys on the payment's account, so a check recorded on a closed account skips the fee with no trace. Skipping now records `ledger.check_fee_not_charged` (reason `closing_check`) on the Activity log. Charging on a later move to the current account was not done: that is exactly how a seller's settlement check moved to the buyer travels, which the owner exempted.
- BUG-004 (low): a check moved onto a closed account (fee taken back) and then back to the current account lost its fee for good. The fee taken back by that closing move now returns with it (`_restore_check_fee`; a fee reversed for any other reason stays off). Test `test_a_check_moved_back_from_a_former_owners_account_carries_its_fee_again`.
- BUG-002 (low): the cost reservation counted base64 file data as text tokens, so a large scan could reserve dollars and hide the assistant. Inline files now count a generous 100 pages each (`ai_usage.request_size`, `FILE_TOKENS`). Test `test_a_file_sent_inline_is_reserved_by_the_page_not_by_its_bytes`.
- BUG-003 (info): a failure other than the caught ones (a reset connection) left its reservation as a successful call. Any exception now settles it as failed. Test `test_any_failure_after_sending_settles_the_reservation_at_its_estimate`.
- EXP-005 (info): a call lost after it was sent was recorded at $0 though it may be billed; it now keeps its estimate (same test). Readers still send no output cap (the estimate assumes 8,192 tokens); noted, not changed, so long readings aren't cut off.
- BUG-006 (info): the 0.129.0 merge left D-PAPERFEE's old accounting bullet and put the new one under D-AI-USAGE; moved back.

## Checked and held

No wrong conflict resolution in the merges and no ID clashes (PR 212's UNIT-27454 renumbered to 27581). The assistant performs no action; my-home answers read only scoped records of the person's current account and own ARC requests; every new view needs sign-in and is in the URL matrix; nothing in logs or audit carries question text or who asked; Gemini's key only through `credentials.get`.

## Aikido (PR 213), round 1: 3 medium

- Check fee evaded on any non-current account (fixed): `_closed_account` makes a check a closing check only on an account closed by a sale on or before today; a future buyer's account, or any other account not open today, still pays. Test `test_a_check_on_a_future_buyers_account_still_carries_the_fee`.
- Inline documents could exceed the reservation (fixed): a PDF's real page count is read (`ai_usage._pages`, 300 tokens a page; an unreadable PDF counts pages by size) and every call now sends `maxOutputTokens` (readers without their own: 65,536), so the reservation covers the whole call and a call that doesn't fit is refused before it is sent. Test `test_a_long_pdf_reserves_every_page_and_every_reader_sends_its_output_cap`.
- Unregistered lower-case names sent to Gemini (partly fixed, the rest answered): synonym learning now sends only words two or more kept questions use (and never capitalised words). The question itself is scrubbed of everything the portal knows (register names, streets, lot numbers, emails, phones, amounts); a name of someone the portal doesn't know, typed by the asker, can't be recognised reliably. The owner chose this design (no "don't include personal details" line, free key acceptable as long as the portal sends nothing identifiable it holds); answered on the PR.

## 0.130.1

0.130.0 was not tagged (main's private-terms check matched a made-up test value). 0.130.1 changes only that test value; this review covers it, logged again on 0.130.1.
