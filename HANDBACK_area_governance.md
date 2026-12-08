# Handback: governance area of the persona walk (B084)

Branch `claude/b084-area-governance`, rebased onto `claude/b083-persona-suite` at 77b62e0 (0.83.0,
with output capture, settings variants, decisions, the quality lint and the mutation check). This
branch has tests and the matrix only, and no product code. VERSION, CHANGELOG.md, CLAUDE.md,
regression/ids/*, regression/manual.yaml and RUNS.md are untouched. No PR.

## Status

- **`regression/scenarios/test_area_governance.py`: 1403 scenarios in 22 functions, all passing.**
  The file is built from four parts, each with its own prefix: A ARC (`a_`), B board meetings
  (`b_`), C e-signatures and letters (`c_`), D elections, resolutions and claims (`d_`).
- **Whole persona suite:** 2670 passed in 10 min with `-n 4`. The guards passed in the same run:
  catalogue, decisions, variants and the quality lint. The last 3 cases (no-login owners as
  meeting-notice recipients) were added after that run; they and the guards pass on their own.
- **Repeatability:** the file (1400 cases then) was run with `-n 4` in two orders: normal, then shuffled with
  `SCENARIO_SHUFFLE=8424`. Each part was also run on its own database during the work, in reverse
  order and one test at a time. Part D freezes the clock for each of its tests (`d_clock`, active
  only for `test_d_*`). The other parts pass their own dates, and nothing reads the network.
- **Lint:** `ruff check . && ruff format --check .` is clean.
- **Baseline:** 16 catalogue files left `baseline_b083`, which went from 86 to 70 entries.
  `BASELINE_MAX` in `test_catalogue_guard.py` is still 86; lower it when you merge (other area
  branches lower it too).

## Areas walked

| Function | Catalogue file | Cases | Mutants killed / equivalent |
|---|---|---|---|
| `arc.acknowledgements` | arc_affected_acknowledgements_062 (plus the ARC half of signing_capacity_142) | 81 | 2 / 0 |
| `arc.multiple_choices` | arc_multiple_choices_071 | 66 | 4 / 0 |
| `arc.paper_inbox` | arc_paper_inbox_071 | 67 | 4 / 0 |
| `arc.two_votes` | arc_two_votes_056 | 83 | 6 / 0 |
| `board.agenda` | board_agenda | 120 | 13 / 1 |
| `board.guided_meeting` | guided_meeting_071 | 34 | 8 / 0 |
| `board.meeting_workspace` | meeting_workspace_069 | 73 | 7 / 1 |
| `governance.voting_page` | governance_streamline | 78 | 11 / 1 |
| `board.actions` | board_actions_068 | 44 | 6 / 0 |
| `esign.envelope` | esign | 83 | 5 / 1 |
| `esign.verify` | esign | 42 | 1 / 0 |
| `esign.seal` | esign | 58 | 4 / 0 |
| `esign.signing_capacity` | signing_capacity_142 | 73 | 4 / 2 |
| `board.annual_letter_flow` | presidents_letter (already mapped upstream for the rename; this walks the workflow) | 57 | 5 / 1 |
| `setup.governing_docs` | governing_docs_048 | 47 | 2 / 0 |
| `election.nominations` | nominations_060 | 134 | 4 / 0 |
| `vote.paper_notices` | nominations_060 | 65 | 4 / 0 |
| `resolution.reads` | resolutions_read_060 | 31 | 2 / 0 |
| `resolution.daily_summary` | resolutions_read_060 | 51 | 2 / 0 |
| `contact.staff_change` | followups_059 | 33 | 2 / 0 |
| `transfer.sellers_notice` | followups_059 | 1 | none: no refused persona, no listed permission |
| `reimbursement.claim` | claims_044 | 82 | 7 / 1 |

- **Mutation results:** `python3 -m regression.scenarios.mutate --function <key> --no-side-effects`
  scores 100% for every function. The first runs scored 50-83% in several functions.
- **Why the first runs scored lower:** mostly the default persona was wrong. It was given a
  permission while still outside the record's scope, so it got 404 either way.
  - The fix was `targets` (the persona who really takes the step), or new scenarios: the ARC
    review CSV export, the claims list, a proxy given by the president, and the manager refused
    publishing and notice approval.
  - Every equivalent mutant has its reason in `DECISIONS`.
- **Side-effect mutants not run here:** the four whole-suite mutants (no audit, no mail, own-matter
  refusals off, scoping off) were not run on this branch.
- **Manual rule breaks:** each part also broke rules in memory with `mock.patch` plugins, touching
  no file, and saw its scenarios go red.
  - Recusal off.
  - Quorum always met.
  - The manager or the sole owner allowed everything.
  - Signer, nominee and neighbor emails skipped.
  - Paper voting notices skipped.
  - Every session treated as freshly checked.
  - The payment-plan audit row skipped.

## How the bar is met

- **Entry points:** every persona action goes through its page, signed in through the real sign-in
  pages (the password, then the authenticator code). Fresh checks come from that session, and a stale
  one from moving a frozen clock, never from switching MFA off. Services are called directly only to
  set a scene or where no page exists (worker jobs), and each such call has a comment saying so.
- **Allowed cases** assert:
  - the records, with exact fields and cents;
  - the state;
  - the audit row: event, actor, no personal data;
  - emails: recipients by persona and facts such as names, titles, dates and links, not tone
    wording, ahead of the 0.85.0 wording pass;
  - Paper mail batches and the people on each letter;
  - PDF markers: the signed PDF's footer, certificate, signers and hash; the voting notice; the
    Annual Board Letter.
- **Refused cases** assert:
  - the exact code: 403 for a step the persona may not take on a page they reach, 404 outside
    their scope, sign-in for anyone without a session, enrollment for the unenrolled login;
  - that nothing changed, with `effects.nothing_changed()` or a database read;
  - the audited refusal where the rule audits one (own matters, D65/D87; a stale fresh check).
- **Every persona is decided** for every function in `matrix.DECISIONS` (refused, allowed, or not
  applicable with a reason).
- **Variants** are declared in `matrix.VARIANTS` and walked with `@variants.cases`. They cover:
  - security level (contact changes, seal certificate, claims, meeting notice approval);
  - setup mode;
  - feature switches: esign, inbox, elections, votes, surveys, consents, renewals, reimbursements,
    summary_paper;
  - governing rules: ARC approvals and appeal approvals, answer-by days, no-response, clock on
    resubmission, resubmit days, board decision rule, consent days, open-meeting items, governance
    calendar lead time, notice days, claim second-approval threshold;
  - the owner's email or paper choice;
  - the mail hold (not production, held, open).
- **States kept local:** a few states the mechanism cannot express stay local, each with a comment:
  - one ARC approval, which loosens a control and so becomes a two-person proposal;
  - a project type switched off;
  - the Gemini key present or absent;
  - quorum by check-ins;
  - the age of the fresh check;
  - a demo citation;
  - a nominations close date set or not;
  - the weekly-digest reader.
- **Excused settings:** `NOT_VARIANTS` gives the reason for each setting read on a function's path
  that isn't walked as one of its variants.

## Bugs

None found, so nothing was fixed and there are no xfails. Questions for the owner follow; each
touches a governance or authorization rule, so none was changed. The scenarios assert today's
behavior.

1. **An own-home signature refusal on a written consent is not audited.** A board member left out
   of a written consent about their own home who presses Sign is refused ("This is your own
   matter"), but no audit row is written. Sending such an item is audited
   (`policy.own_matter_refused`). If D65's audited refusal should cover signing, the fix is a
   one-line `conflicts.audit_refusal` before the raise.
2. **A home added by hand to an ARC acknowledgement list does not recuse its owners.** Recusal
   covers the request's home, its affected homes and its recorded neighbors. Should "asked to
   acknowledge" recuse too?
3. **An ARC reviewer's attempt to add their own home as affected is refused but not audited** as
   an own-matter refusal. It is refused before they are a party, which fits BUG-002's wording.
4. **ARC reviewers can open "Print a blank paper application" but see an empty owner list.** The
   owners are scoped by `lot.view_all`, which reviewers lack. Widening it would show reviewers the
   register.
5. **The manager is asked on My items to send the paper voting notices.** That matches the
   manager's `mail.print` permission; the catalogue says "asks the board".
6. **A tenant gets no daily resolutions summary.** Only owners and account contacts get it, which
   matches "homeowner login".
7. **The auditor can read executive-session meeting pages** (`document.view_board`), with every
   action refused. "Board only" is read as "never owners".

## Catalogue wording to update (not bugs)

- **board_agenda, one confirmation for several decisions:** D168 (2026-12-01) removed the fresh
  check from the batch, and each vote now records whether there was one. The line "one fresh check
  ... the window expiring and asking again" describes behavior that no longer exists. The scenarios
  walk a recent and a stale session instead.
- **resolutions_read_060:** the page says "New" / "Clear the new badge", where the catalogue says
  "Unread" / "Mark as read".
- **meeting_workspace_069:** since 0.83.0 the meeting notice is drafted in the workspace and
  approved by a different board member on the notice page; it is walked that way.

## Not walked, and why

- **Covered by unit tests:**
  - the digital seal's PDF validation (pyHanko) and uploading a CA-issued PKCS#12;
  - standing acknowledgements for newly seated board members;
  - QR decoding and broken or oversized scans in the ARC inbox;
  - the Annual Board Letter's "Write" My item, which needs a closed fiscal year that the persona
    books don't have;
  - the daily summary's pause on the test box.
- **Person-only (manual.yaml):** the guided meeting's screen-share layout, multi-select and the
  upload progress bar on a phone.
- **Other areas:**
  - board_actions_068 rows about invoices, refunds, access review and RSVP "Full" belong to the
    finance, people and events areas;
  - the bounce of the seller's notice belongs to comms;
  - the budget pages belong to finance (budget adoption is walked here through the agenda).

## Check IDs

`HANDBACK_area_governance_ids.yaml`: 1403 proposed IDs (SCN-1253 to SCN-2655), numbered on from
the highest in `HANDBACK_persona_suite_ids.yaml`. Renumber on merge if other area branches used
the same range.
