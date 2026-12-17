# Security review: help assistant (D-ASSISTANT, D-AI-USAGE), branch `claude/project-thread-p11avt`

The AI help assistant (releases A and B and stage 2 in one change, owner 2026-12-17), the AI usage records and monthly AI limit for every AI feature, and Gemini's provider test by day. Three fresh, read-only reviewers that had not written the code (bugs, claims, exposure) covered `origin/main..HEAD` (0.128.0 merged in). bandit clean; pip-audit found no known vulnerabilities.

**Counts:** high 0, medium 7 (all fixed; SEC-001 and EXP-002 are one), low 9 (all fixed), info 2.

## Findings (all fixed in place)

- SEC-001 / EXP-002 (medium): personal details leaked past `scrub()` (first or last name alone, "Last, First", "14 Hillcrest Ln", "#14", 7-digit phones, amounts). Now the register's single name words, any house number with a street-like word or a register street name, `#N`, short phones and dollar amounts are removed too. Test `test_scrub_removes_short_forms_of_names_addresses_and_numbers`.
- SEC-002 (medium): a nameless question could be tied to its asker through the Activity log (actor, moment, outcome, passage count), and the "manager" audience named one person. No audit event per question now (the question changes no record), questions are kept to the day only, and the audience is "resident" or "staff". Test `test_questions_are_kept_to_the_day_and_never_name_a_kind_of_one`.
- EXP-001 (medium): the manager got Approval rules passages though `approval_rules.view` is board and sysadmin only. Those passages now need that permission. Test `test_the_manager_gets_settings_but_never_approval_rules`.
- BUG-001 (medium): the library was not rebuilt when a document's malware scan finished; readability and the document date are now in the fingerprint.
- BUG-002 (medium) and BUG-003 (low): an amendment found alone now brings the newer amendments of its section, the newest of each section is always kept, and the newest is shown beside a cited older one. Test `test_an_old_amendment_found_alone_brings_the_newer_one`.
- BUG-004 (low): agreeing after the proposer lost the right now fails plainly (PermissionDenied caught). Test `test_agreeing_after_the_proposer_lost_the_right_fails_plainly`.
- BUG-005 (low): the single feature switch and the configuration import now say the assistant waits for a second board member instead of "switched on".
- BUG-006 / EXP-003 (low): the per-person count is taken under an advisory lock and a failed AI call no longer uses up a question. Test `test_a_failed_ai_call_does_not_use_up_a_question`.
- BUG-007 (low): a failed Gemini test hides the button for 15 minutes only, like a failed request, instead of until 7 a.m. Test `test_a_late_failed_gemini_test_hides_the_button_for_15_minutes_only`.
- BUG-008 (low): the amended section is the one named beside "is amended" (three levels allowed); roman sub-items stay with their item; "25.00" is not a section. Test `test_the_amended_section_is_the_one_named_beside_amended`.
- SEC-003 (low): document passages are scrubbed when the library is built, so signature pages and exhibits send no names to the AI.
- SEC-004 (low): the support check counts only the cited passages (never the question) and a summary saying "not" needs a passage that does. Test `test_a_summary_resting_on_the_question_alone_is_dropped`.
- EXP-004, EXP-005 (info): prompt injection reaches only the asker's own summary text; links, intents and records stay portal-controlled; feedback, templates and the script have no IDOR, CSRF or XSS issue.
