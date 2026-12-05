# Security review: 0.77.0 (pay panel, events, inbox, analytics and Clarity)

Diff-scoped security review and bug review (Opus, a fresh read-only reviewer), 2026-12-05. Scope: `git diff origin/main...claude/integ-077` at `8b7ce52`: the four builder branches `claude/b077-pay-panel`, `claude/b077-events`, `claude/b077-inbox`, `claude/b077-analytics` and the integration. bandit on the changed modules: nothing; pip-audit on `requirements/base.txt`: no known vulnerabilities.

## Findings

| ID | Severity | Finding | Resolution |
|---|---|---|---|
| R-1 | medium | A household is keyed by home and side only, so after a sale or a new tenancy the new household's RSVP form showed the previous household's counts and "last changed by" name, and former people's answers merged into the new household's head-count line. | Fixed: `rsvp._household_since` (the open account's opening, or the earliest current tenant's start); counts saved before it are ignored (`households_for`, `tally`); answers of people no longer in the household are their own line. Tests `test_a_new_household_never_inherits_the_last_ones_counts_or_name`, `test_a_former_owners_answer_is_their_own_line_on_the_head_count`. |
| R-2 | medium | Clarity records the page address; strict masking hides text, not the URL, so searches (`?q=` with names) and person pages would send names to Microsoft. | Fixed: Clarity never loads on an address with a query string, nor on pages whose name holds search, people, person, directory, contact or resume. Tests `test_clarity_never_loads_on_an_address_with_a_query_string`, `test_clarity_never_loads_on_pages_that_name_people`. |
| R-3 | low | Quadratic regex on long runs of spaces in the payment wording check (about 1 s per hostile email); the subject was not cut to length. | Fixed: `\s{0,3}`, subject cut to 500 characters; 20,000 spaces now take no measurable time. |
| R-4 | low | Site use: a masked count could be worked out (dead-end share, quick exits as entries less continued, one masked role as the total less the others). | Fixed: `shown_split` / `shown_parts` hide the part or a second role ("–") whenever subtraction would reveal a small number. Tests `test_a_part_is_hidden_when_it_or_the_rest_is_small`, `test_one_small_role_hides_the_next_smallest_too`. |
| R-5 | low (defense in depth) | The type-ahead moves parsed nodes into the page; safe while the fragment is autoescaped and the CSP forbids inline script. | No change: the CSP has no `'unsafe-inline'` for scripts (tested); noted. |
| R-6 | low (performance) | The first Inbox list loads after the upgrade check up to 50 stored originals each. | No change in 0.77.0: once per email; to move to the worker if the owner notices. |
| R-7 | info | The sysadmin alone can switch Clarity on and choose its project (owner-approved, board emailed). The bring-list printout needs a committee running the event (board passes through `committee.manage`). | Recorded. |
