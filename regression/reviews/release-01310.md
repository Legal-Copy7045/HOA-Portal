# Security review: release 0.131.0 (`v0.130.0..claude/project-thread-ey5xye`)

Release 0.131.0 (owner 2026-12-18): Acorn, the help assistant's mascot (folded PR 214: D-ACORN, scrolling panel, friendly can't-answer lines), Gemini busy retries, failure reasons and "Send this question to the board" (folded PR 218: D-AI-RETRY, D-ASSISTANT-SEND, core 0049, Article passage splitting), the narrowed private-terms check (folded PR 216) and the scrub test's made-up values. Three fresh, read-only reviewers that had not written the code (bugs, claims, exposure), run on PR 214's diff first and again on PR 218's diff. bandit clean; pip-audit clean.

**Counts:** high 0, medium 1 (fixed), low 6 (fixed), info 7 (3 fixed in docs or code, 4 noted). Every security claim checked against the diff holds.

## Findings fixed

- EXP-001 (medium, PR 218): the send-to-board conversation (questions and the answers as shown, including the person's own "my home" lines) is kept in the session row, and nothing deleted ended sessions, so it lasted in `django_session` and every backup, whatever `assistant.keep_days` says. The daily `assistant_purge` now deletes ended sessions; docs say the text is tied to the sign-in until then. Test `test_the_daily_purge_deletes_ended_sessions_with_their_conversation`.
- BUG-001 / EXP-002 (low, PR 218): a blocked, cut-off or unreadable answer (recorded as a failure from this release) hid Ask Acorn for everyone for 15 minutes, so an owner could trip the safety filter to switch it off for the community. Content failures (`ai_usage.CONTENT_FAILURES`) no longer count in `recently_failed`. Tests `test_a_blocked_answer_says_so`, `test_a_content_failure_does_not_hide_an_earlier_service_failure`.
- BUG-002 (low, PR 218): an ARTICLE heading with its title on the same line swallowed the next all-capitals line, deleting a "SECTION 6.1 FENCES" heading and mislabelling the passage. The title line is taken only when the heading line has none, and never a SECTION line. Test `test_a_titled_article_heading_keeps_the_section_heading_after_it`.
- BUG-003 (low, PR 218): `_unreadable` raised KeyError on an answer whose candidates were an object, leaving the reservation unsettled. KeyError is caught. Test `test_an_odd_answer_shape_is_a_bad_reply_not_a_crash`.
- BUG-001 (low, PR 214): "try again in a minute" was shown when the month's AI allowance was used up or no key was set. A busy line shows only for a short failure (`ai_usage.only_briefly_down`), else a plain "away" line. Test `test_try_again_shows_only_when_the_ai_is_briefly_down`.
- BUG-002 (low, PR 214): playful not-found lines appeared on money, fine and legal questions. Those questions (`assistant.SERIOUS`) get a plain sentence. Test `test_money_fine_and_legal_questions_get_a_plain_sentence_not_a_joke`.
- EXP-003 (info, PR 218): the send message was cut at 10,000 characters silently; the server now refuses over 2,000 (`MAX_SEND`). Test `test_a_message_over_the_limit_is_refused_not_cut`.
- EXP-004 (info, PR 218): retried HTTP errors are closed before the next try.
- BUG-003 (info, PR 214) and SEC-001 (info, PR 218): docs quoted a message that doesn't exist and overstated the retries (letters are not retried; the pinned model is a fourth try); corrected in docs/claude/assistant.md and the CHANGELOG. BUG-004 (info): the used-up footer said "ask the board" twice; fixed.

## Noted, not changed (queued for catch-up)

- EXP-002 (info, PR 214): an expired session or CSRF failure in the panel shows a busy line rather than "sign in again".
- BUG-004 (info, PR 218): each retry uses the caller's full timeout, so a slow outage can hold a web worker for several timeouts; a total deadline would bound it.
- EXP-004 part (info): a failure after the fallback is recorded under the original model name.
- SEC-002 (info, PR 218): the session holds question text tied to the asker until it ends (documented above).

## Checked and held

No new anonymous page; `assistant_send` is login-only, gated by the assistant feature, in the URL matrix, reads only the caller's own session history (404 otherwise) and files only for homes `operations.request_lots` allows (checked again in `submit_request`); audit carries a request id and a yes/no only; reason codes are fixed strings shown only to the sysadmin; the Acorn drawing is decorative SVG with no script, and question text is set with textContent. PR 216's privacy guard still fails main on an exact real value.

## PR 199 (moved to 0.132)

The email-without-a-login work was reviewed before the release was switched to Acorn; its findings (1 medium shared by all three reviewers, 1 medium, 4 lower) are in the project's release-0132-nologin notes and go with that release.
