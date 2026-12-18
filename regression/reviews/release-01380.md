# Security review: release 0.138.0 (`v0.137.0..claude/project-thread-vxl835`)

Release 0.138.0 folds the catch-up batch (PR 227: D-FAB-CLEAR, whole-codebase review lows L-1 to L-3, meetings BUG-006, Acorn lows; PRs 203, 207, 209), Acorn's instant panel, About Acorn, next payment and in-panel send (PR 238), the page-aware welcome and American English (PR 240), the newcomer welcome (PR 242) and owners' common questions (PR 241, community 0059, D-ASSISTANT-COMMON). PR 241 had no review before this one; the others had their builders' reviews and early Aikido rounds.

**Counts:** high 0, medium 0 (review); 3 low fixed, 3 info (2 fixed, 1 noted). Aikido early round on PR 243: 3 medium, all fixed. Aikido high on PR 227 (26f4266e): fixed.

## Fixed (this review)

- BUG-01 (low): the in-panel send form, posted after the sign-in ended, replaced the form with "[object Object]" and lost the typed message. It now keeps the form and shows the signed-out line (`static/js/assistant.js`).
- BUG-02 (low): opening the send form after the sign-in ended put the sign-in page inside Acorn's panel. A redirect, 401 or 403 now shows the signed-out line.
- BUG-03 (low): `scrub_unknown_names` removed brand words owners ask about ("Airbnb", "Jacuzzi") from what the AI and the board read. Words on the fixed `SYNONYMS` list are kept (never learned words, which come from someone's question).
- INFO-01: quick answers recorded the question without the unknown-name scrub; now scrubbed (also Aikido medium, below).
- INFO-03: About Acorn now names the How it works pages, next payment and who is on the board.

## Noted

- INFO-02: production's refusal of the example `CREDENTIALS_PUBLIC_KEY`/`CREDENTIALS_KEK_ID` reads `.env.example` from the image; a test checks `.dockerignore` keeps it. The `dev-insecure` prefix check does not depend on the file.

## Aikido

- PR 227, check code HIGH on 26f4266e: the SHA-256 hashes of the `.env.example` values held in `core/settings/production.py` and allowed in `.gitleaks.toml` read as secrets. Production now reads the values from the shipped `.env.example`; no values or hashes in code; allowance removed; test `test_the_example_values_are_read_from_the_shipped_env_example_not_held_in_code`.
- PR 243 early round, 3 medium, fixed: a topic request's audit events now follow its agenda item through the one-to-one link (`_parent_field`); live-meeting events naming a private agenda item (`item_id`) or an executive phase are withheld from viewers without executive access (`_withhold`); quick answers record the scrubbed question. Round 2 ("partially fixed"): `meeting.vote_cast` carries only `decision_id` and `meeting.action_item_done` only `action_id`; both now resolve to their agenda item (or a private action item) and are withheld the same way. Tests `test_a_topic_request_follows_its_agenda_item`, `test_live_events_of_a_private_item_on_an_open_meeting_are_withheld`, `test_a_quick_question_keeps_no_unknown_name_for_the_board`.

## Catch-up issues closed

- #247 the Dockerfile's `# syntax=` frontend pinned by digest (`test_the_dockerfile_frontend_is_pinned_by_digest`).
- #249 the refund email is sent on commit (`test_the_owners_are_told_only_once_the_refund_is_committed`).
- #259 CLM-001 names the public branding pictures, home redirect and health check (PR 227).
- Left open: #248 (portal-only answers while the AI is unavailable: a behaviour change, not small).
