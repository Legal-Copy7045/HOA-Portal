# Release 0.87.0 integration

Integration branch `claude/integ-0870`, from `origin/main` 0.86.0 (`583aa31f`). Integrator: Opus. Owner (2026-12-08): release as soon as possible, everything together. All four feature branches were built on Opus; the committee-card fix came from the coordinator.

Merged one at a time, in this order (approval rules was still being moved onto main when SES and the others were ready, so it was taken as soon as its builder said it was on main):

| # | Branch | Head | Builder model | What |
|---|---|---|---|---|
| 1 | `claude/b086-test-speed` | `32305302`, then `477f5927` | Opus | CI: last run's failures first, "Affected tests first"; faster sign-in |
| 2 | `claude/b086-approval-rules` | `08f5275c` | Opus | Approval rules (D181 and its addendum) |
| 3 | `claude/b087-brevo` | `b578a88` | Opus | Amazon SES and the email usage counter |
| - | `claude/b087-committee-card` | `3db16032` | coordinator (owner fix) | Committees card on Our community |
| 4 | `claude/b087-docs-walks` | `efdd12ba` | Opus | Documentation refresh and persona walks |

Also taken from the coordinator's branch `claude/festive-carson-c60uuq` (`5451910`): `docs/claude/roadmap.md`, and the "Release readiness" section of `docs/claude/development.md` (owner 2026-12-08).

## 1. CI fail-fast and affected tests first; faster sign-in (`claude/b086-test-speed`, Opus)

- Merged cleanly onto main. `.github/workflows/ci.yml` changes (the test-shard job: "Affected tests first", checkout depth 2, the summary step), so this release's tests run on GitHub's runners (`.github/changes.yaml` pins group).
- **Not applied, for later:** the optional `actions/cache` patch for GitHub's runners (Part 1, "GitHub's runners"). Its action pin could not be verified from the integration environment. Until it lands, GitHub-runner runs keep the normal order; the owner's PC (Bruce) uses the last-failures file.
- Head `477f5927` adds Part 3, sign-in without the navigation counts (`accounts/adapter.py`): allauth's messages are rendered without the request. Checked here: the portal's message template renders messages autoescaped (no `|safe`), so passing the unescaped text through is safe.
- At merge with approval rules, `.github/scripts/test_database.sh` conflicted on context only (approval rules does not change it relative to main); the fail-fast block was kept.

## 2. Approval rules (D181 addendum, `claude/b086-approval-rules`, Opus)

- Migration `core/0041_approval_rules` depends on `core/0040_environmentappearance`.
- Conflicts: `.github/scripts/test_database.sh` (above). In `docs/decisions.md`, D181 had landed after D186; it is moved between D180 and D182.
- SES (item 3) is registered like SMTP2Go (`approval=True`, not pinned), so `credentials.rule_for` gives it the "Change other service keys" row (`keys.service_change`): SES key changes follow the Approval rules page with no extra code (the SES handback's note 7).
- IDs: the handback's proposed `UNIT-19300..` were not used; its tests got the next free numbers with everyone else's (below). Manual checks MAN-730..734, its block.

## 3. Amazon SES and the email usage counter (`claude/b087-brevo`, Opus)

- Migration `comms/0050_ses_usage` depends on `comms/0049_staff_replies_and_topic_moves`. `.gitleaks.toml` is main's (the SigV4 example entry in main's form); the branch does not change it.
- Conflicts with approval rules, resolved keeping approval rules' wording and adding SES:
  - `docs/manual/sysadmin-setup.md`, the key-approval table: approval rules' rows, with "Amazon SES" added to the email services.
  - `templates/core/keys_service.html`: approval rules' bank-connection sentence (from the rule), with SES's one-line SMTP2Go/SES comparison.
  - `docs/decisions.md`: SES does not change it; approval rules' side kept.
- IDs: `test_security_level.py::test_email_keys_follow_the_level[high|medium|low]` became `[<level>-smtp2go]` and keep UNIT-6028..6030; the `[<level>-ses]` cases are new. Manual checks MAN-750..755, its block.
- The handback's open notes (AWS shapes written from memory, confirmed by MAN-750 and MAN-752; recipients counted, not messages; the sysadmin's usage line is a health check because a sysadmin has no My items; `set-ses.sh` saves before checking) are in its appendix below.

## Committees card (`claude/b087-committee-card`, owner fix via the coordinator)

- `templates/core/our_community.html`, one CSS rule, a new test in `core/tests/test_our_community.py`. Run here (see Tests).
- Head `dda12fa2` (owner follow-up): members listed as "Members: <names>", no chair label; taken as a second merge.

## 4. Documentation refresh and persona walks (`claude/b087-docs-walks`, Opus)

- Built from v0.86.0; merged cleanly after the other three. The coordinator warned it was written before Approval rules and SES reached the manuals: checked by counting "Approval rules", "Amazon SES" and the email limits in `docs/manual` before and after the merge. One sentence had gone, in `docs/manual/sysadmin-setup.md`'s Site color scheme paragraph ("It is not a security change, so it is not on the Approval rules page."), and is restored; the SES and email-limit text is all there.
- IDs: the handback's proposed SCN-6085..6205 overlapped this branch's SCN-6085..6163; its 121 persona walks got SCN-6164..6284. Manual checks MAN-760..762, its block, with the keys of its proposed `manual.yaml` entries.
- Its open notes (navigation comments naming removed sections, the Setup guide's "People and sign-in" vs "People and access", two links on Server tasks with a trailing "...", My profile's "directory and email choices") are left for 0.88.0; see its appendix.

## Release security review and its outcomes

The coordinator's 0.87.0 security review ran on `314be98d` (items 1-3 and the committee card) in parallel with a manual CI run. Findings: 1 HIGH and 3 MEDIUM in approval rules, smaller ones in SES, one in fail-fast. Per the coordinator, every finding (B1-B6, C1-C6, E1-E3) is fixed or documented; the ones this branch carries:

| Finding | Where | Outcome |
|---|---|---|
| B1 (HIGH) a notice could be dropped by changing the approver at the same time | approval rules | Fixed (`576930e3`): a shorter wait or notice is always a loosening; only a preset drops a notice, to exactly that level's pair, never on rows with a wait before the step or on the rows guarding the rules (`NOTICE_ALWAYS_LOOSENS`). |
| B2 a sysadmin off the board completed "one board member" steps | approval rules | Fixed: key changes, the pin move and guarded server tasks need a board member. |
| B3 SES reports for a send not yet recorded were dropped | SES | Fixed (`5e2704ff`): kept in the queue for an hour after the send. |
| B4 some one-person completions were not recorded or emailed | approval rules | Fixed: every one-person completion under a row's own value asks a fresh check, is recorded (`ApprovalRuleUse`) and emailed (disbursements, petty cash, capital projects, insurance, vendor onboarding, owner communications, operations). |
| B5 the escalation fallback skipped the fresh check | approval rules | Fixed. |
| B6 two CI shards shared one last-failures file | fail-fast | Fixed on this branch (`570c4c6`): `<name>.shard-K-of-N.json`. |
| C4, C5 | approval rules | Fixed (`576930e3`; C5's test in `test_approval_rules_review_0870.py`). |
| E3 SQS/SNS policies in the manual too broad | SES docs | Fixed (`5e2704ff`). |
| Others (C1-C3, C6, E1, E2, SES nits) | | Fixed or documented on the builders' branches, per the coordinator; signing secrets hidden from error reports and not-spam complaints ignored (`5e2704ff`). |

The review-fix tests (`core/tests/test_approval_rules_review_0870.py`, 9 functions) got the next free IDs, UNIT-20674..20739 with their parametrized cases and the renamed cases in `test_approval_rules.py`, instead of the proposed UNIT-19363..19371.

## IDs, manual checks, decisions

- Unit and scenario IDs for every new test in the merged branches: next free numbers after main's highest (UNIT-20412, SCN-6084), issued with `regression/run.py`'s own registry: UNIT-20413..UNIT-20666 (254) and SCN-6085..SCN-6163 (79). Nothing was renumbered.
- Manual checks: MAN-730..734 (approval rules) and MAN-750..755 (SES) in `regression/manual.yaml` and `regression/ids/manual.yaml`; no collision with main's highest (MAN-723).
- Decisions: no new D numbers (D181 is approval rules' reserved number; main's highest stays D186).

## Tests

Local Postgres 16 (UTF-8, CI's settings: fsync off, 512 locks per transaction), Python 3.13, 4 cores.

- Gate after item 1 (`run.py gate` + `test_failfast.py`, `test_affected_tests.py`, `test_ci_shards.py`, `test_ci_local_runner.py`, `-n 4`): lint, migrations, secrets pass; 2,787 tests passed.
- Gate after items 1-3 and the committee card (`run.py gate` + all 62 test files the merged branches added or changed, plus `governance/tests/test_committees.py`, `-n 4 --dist worksteal`): lint, migrations, secrets pass; 7,837 tests passed.
- `run.py --stage ci`: first run 13/14, bandit B607 on test-speed's new `regression/tests/test_affected_tests.py` (a `git` call by name); `# nosec B603 B607` as the other git helpers; then 14/14.
- Note for local runs: a Postgres cluster created with SQL_ASCII encoding makes psycopg return names as bytes, so the template's append-only-trigger check never matches and every worker rebuilds the template in turn (about 26 minutes lost on the first gate). CI's image is UTF-8; the local cluster was recreated as UTF-8.

- Early whole-suite run on `314be98d` (before item 4, CI's form, from zero), shard 0/2: 11,497 passed, 10 failed, three integration gaps between the branches, fixed here:
  - `core/maskcopy_fields.py` did not classify SES's new `comms.EmailUsageNotice.period` and `.provider` (codes): the masked copy refused, 8 tests (`test_maskcopy.py`, `test_phone_signin.py::test_the_masked_copy_masks_sign_in_numbers`).
  - `core/keep_config.py` did not classify approval rules' delayed kind `rules.household_private` (the 0.86.0 privacy setting's notice): a configuration kind, kept like `rules.loosen`.
  - `core/tests/test_query_budget.py`: the sysadmin's home page needs 60 queries, 2 more than its budget: SES's Email usage health check counts the day's and the month's email. Budget 58 -> 60, with the reason.
  - The four files rerun: 110 passed.
- Review finding B6 (the integrator's): `core/tests/failfast.py` gives each shard of a split run its own last-failures file (`<name>.shard-K-of-N.json`); the affected-tests step reads its shard's list through `SHARD`. Three new tests; `test_failfast.py` and `test_affected_tests.py` 26 passed.
- Committee card head `dda12fa2`: `test_our_community.py` and `governance/tests/test_committees.py` 52 passed. A person's name quoted in the new test's docstring (from the owner's screen) was replaced with "<a member>"; it remains in that branch's commit history.

- SES review fixes, `claude/b087-brevo` head `5e2704ff` (B3: a report for a message the portal has not recorded yet stays in the queue for an hour after the send; E3: narrower SQS and SNS policies in the manual; signing secrets hidden from error reports; not-spam complaints ignored). Merged cleanly; `test_ses.py`, `test_email_usage.py`, `test_keys_ses.py` 101 passed; 4 new tests UNIT-20670..20673. Nit, left: a report whose `mail.timestamp` is in the future is kept until SQS's own retention drops it (only the association's configured queue feeds this).

- docs-walks `efdd12ba`: `test_pa_law.py` (with the new email-limit guidance) and `test_us_english.py` pass.
- Approval rules review fixes (`576930e3`, `56973b4d`): approval rules, keys, browser operations, security level, rule guard, disbursements, vendor onboarding, owner communications, capital and insurance tests, 791 passed.

### Release readiness run (owner 2026-12-08 rules)

On the final integration head `fc9b8b3`, every branch in, in CI's form: `pytest -p no:cacheprovider -rfE --shard K/2 -n auto --dist worksteal`, each shard on a database migrated from zero (`HOA_TEST_DB_TEMPLATE=0`, fresh names `hoa_rr0`, `hoa_rr1`), CI's Postgres settings, nothing cut short.

| Shard | Result | Time |
|---|---|---|
| 0/2 | 11,605 passed, 4 skipped, 0 failed | 27 min 27 s |
| 1/2 | 11,605 passed, 4 skipped, 0 failed | 27 min 45 s |

- `run.py --stage ci` on `fc9b8b3`: 14/14.
- The earlier runs that found the gaps fixed above: on `314be98d` (shard 0/2 here: 10 failed; GitHub's manual CI run, shard 1/2: 9 failed, 8 of them the same masked-copy gap and one `test_pa_law`).
- The persona suite once shuffled (`SCENARIO_SHUFFLE=8709`, `regression/scenarios`, `-n auto --dist worksteal`, from zero): 6,316 passed, 0 failed (17 min 32 s). Its two-shard run is part of the shards above.
- Local runs were as root (git refuses this checkout to another user without a safe-directory setting); the gate's tests ran as a non-root user, as CI does.

## Appendix: HANDBACK_ci_failfast.md (verbatim)

### Handback: 0.87.0 CI runs the last run's failures first (branch `claude/b087-ci-failfast`)

Owner 2026-12-08 ("Yes, do that"), via the coordinator. Base: `origin/claude/integ-0860` (3949446).
Part 1, last run's failures first: tests, conftest and `.github/scripts/test_database.sh`; no workflow change.

Part 2, widened by the coordinator: an "Affected tests first" step. This **changes
`.github/workflows/ci.yml`** (the test-shard job only: one new step, checkout `fetch-depth: 2`, and
the summary step reads the new step), so this pull request's tests run on GitHub's runners
(EXP-001). No action was added or re-pinned. Nothing is skipped: when the affected tests pass, the
whole suite runs as before. Every limit is unchanged (180 min jobs); the new subprocesses have
3-hour timeouts.

#### Design

- `core/tests/failfast.py` (new), wired into the root `conftest.py`:
  - **Reading:** `HOA_TEST_FAILFAST_FILE` names a JSON file (`format`, `repository`, `failed`).
    Unset means the feature is off. A missing, unreadable, corrupt or foreign file (another format
    or `GITHUB_REPOSITORY`) gives the normal order. At most 500 ids are read or written, and only
    strings shaped like node ids are accepted.
  - **Ordering:** `pytest_collection_modifyitems` picks the shard first (unchanged), then reorders,
    so a failed test still runs in its own shard. The hook runs after the scenario shuffle and after
    pytest-django's own sort.
    - xdist 3.8's worksteal first hands each worker a contiguous slice (`pending[:len // nodes_left]`),
      so the earlier failures are placed at the start of each worker's slice. They start at once on
      all workers, and every other test keeps its relative order, so module fixtures stay together.
    - `chunk_sizes` reproduces worksteal's split; a test checks it against the algorithm.
    - Under xdist the ordering survives, so no separate "failed ids first" step was needed.
  - **Early report:** the controlling process learns the collected ids from
    `pytest_xdist_node_collection_finished`, or from its own collection without xdist. Once every
    earlier failure has finished (its teardown report), it prints
    `failfast: the N tests that failed last time ran first: K failed again, M passed`, plus the ids,
    on the terminal and in `GITHUB_STEP_SUMMARY`, minutes into the run.
  - **Recording:** at the end the controlling process replaces the file with this run's failures
    (failed setup, call or teardown). A green run empties it. An interrupted run, or one with no
    tests or a collection error, keeps the old list. Writes are atomic.
- **Bruce:** `test_database.sh` exports `HOA_TEST_FAILFAST_FILE` only when `RUNNER_ENVIRONMENT=self-hosted`
  and `GITHUB_JOB=test-shard`. That leaves out the mutation check, which shares the script and whose
  mutants fail on purpose.
  - The file is `<_work>/_hoa_test_failfast/<owner_repo>/<key>.json` (folder mode 700). The key is
    `pr-<N>` from `refs/pull/<N>/merge`, otherwise `branch-<name>`, with names sanitized.
  - It is written by this repository's runs only: the path carries the repository, and the file
    must name it.
- **GitHub's runners (not applied):** these need `actions/cache` in `ci.yml`. That is a workflow
  change, and I could not verify a commit SHA for `actions/cache` from here (this session may read
  only this repository). Until it lands, GitHub-runner runs keep the normal order, which is the same
  as today. The minimal patch, for the coordinator to pin and apply:

```yaml
      # in job test-shard, before "pytest":
      - name: Last run's failures (GitHub's runners)
        if: runner.environment == 'github-hosted'
        uses: actions/cache/restore@<sha>  # v4.x
        with:
          path: .failfast
          key: failfast-${{ github.ref }}-${{ matrix.shard }}-${{ github.run_id }}-${{ github.run_attempt }}
          restore-keys: failfast-${{ github.ref }}-${{ matrix.shard }}-
      # after "pytest":
      - name: Keep this run's failures (GitHub's runners)
        if: always() && runner.environment == 'github-hosted' && hashFiles('.failfast/last-failed.json') != ''
        uses: actions/cache/save@<sha>  # v4.x
        with:
          path: .failfast
          key: failfast-${{ github.ref }}-${{ matrix.shard }}-${{ github.run_id }}-${{ github.run_attempt }}
```

  `test_database.sh` would then also export, for `github-hosted` runners,
  `HOA_TEST_FAILFAST_FILE=$GITHUB_WORKSPACE/.failfast/last-failed.json`. One cache per shard: a
  failure that moves to the other shard after tests are added is just not put first.

#### Part 2: Affected tests first

- `regression/tools/affected_tests.py` (local: `python3 regression/tools/affected_tests.py [--base origin/main] [--cap N]`)
  prints pytest arguments, strongest first, each only once:
  1. the last run's failures;
  2. changed test files that still exist;
  3. test files importing a changed module, or importing a `services.py`/`models.py` that imports
     one (from an `ast` import map built at run time, about 5 s for the repository);
  4. test files naming a changed template (`app/page.html`), a URL name added or removed in a
     `urls.py`, or a string literal added or removed in the diff (12 to 200 characters, at most 300
     literals), ordered by number of matches.
  - The cap is 2,000 tests (each file counted by its `def test_` lines), taken by kind in that order.
  - No git, or an unknown base: only the last failures. An empty diff: the same.
  - Not done yet: `run.py gate` does not call it (optional in the brief).
- In `ci.yml`, step "Affected tests first", before the full run in each test job:
  - Selection: a pull request compares with `HEAD^1` (the merge commit's base, hence checkout depth
    2); other events (dispatch, schedule) select only the last failures.
  - The run: `pytest -rfE --shard "$SHARD" -n auto --dist worksteal @affected.txt`, with no `-x`, on
    the job's same throwaway database. On Bruce the template is restored or reused, so the full run
    then reuses it.
  - If it fails, the job ends red there. The summary step writes "The full suite did not run because
    affected tests failed" and that step's failures; `test` and `ci-result` see a failed shard.
  - If it passes, the full run follows unchanged, **the affected tests included again** (not
    deselected: simpler, and the full run stays the complete gate).
  - Exit 4 or 5 (a stale id in the last-failed list, or nothing of the selection in this shard) does
    not fail the step; the full run follows.
  - The step's failures also replace the last-failed list (the recorder runs in both pytest calls).
- Measured locally (4 cores, template reused): for this branch's own change (16 files, 252 tests),
  selection about 5 s plus 31 s of tests, **37 s** in all. **Not measured on GitHub's runners**: that
  needs this branch pushed and a pull request, which this session is not cleared to do (see the
  message).
- Policy note: when an affected test fails, that run no longer reports the rest of the suite.
  Failures elsewhere show only after the fix is pushed.

#### Checked

- `core/tests/test_failfast.py` has 17 tests:
  - Write and read back, deduplicated.
  - Missing, corrupt, wrong-format, other-repository and non-list files give the normal order.
  - Unset variable means no change.
  - The 500-id limit holds on write and on read.
  - The slice sizes match worksteal.
  - Failures go first with nothing lost or repeated, and the other tests keep their order.
  - Every worker's slice starts with a failure.
  - The shard is picked before the order, through the real root hook.
  - The early report fires once, also for a setup error.
  - Recording: an interrupted run keeps the list; a failed or green run replaces it.
  - Workers never record.
  - A real `pytest -n 2 --dist worksteal` subprocess over 200 tests across three runs: the first
    records 2 failures, the second starts each worker with one of them, runs all 200 and prints
    "2 failed again", the third (now passing) prints "0 failed again, 2 passed" and empties the list.
- On real suite files, with a planted list of three ids (including a shuffled persona scenario):
  `-n 4 --dist worksteal --shard 0/1` printed the report line mid-run; 240 passed and the list was
  emptied.
- Gate: see the coordinator message.

- `regression/tests/test_affected_tests.py` has 6 tests, on a throwaway git repository:
  - An empty diff selects only the failures.
  - No git or no base selects nothing but the failures.
  - A changed module selects its importers and the importers of the `services.py` that imports it,
    plus a test naming a removed literal.
  - A changed template, URL name or test file selects exactly those tests.
  - The cap holds, strongest first.
  - The command prints one argument per line.
- The CI-config tests (`test_image_pins`, `test_ci_shards`, `test_ci_local_runner`,
  `test_mutation_workflow` and the other workflow tests: 172) pass with the new step.

#### Proposed IDs and changelog

New: `core/tests/test_failfast.py::*` (17) and `regression/tests/test_affected_tests.py::*` (6);
catalogue entries added in `platform.yaml`.
CHANGELOG (0.87.0): "CI runs the tests a change affects first (the last run's failures, the changed
tests, the tests importing a changed module or naming a changed template, URL or text) and stops
there when one fails; otherwise the whole suite runs as before. On the owner's PC the previous run's
failures also run first inside the full run, and a line says within minutes whether they failed
again."

#### Part 3: sign-in without the navigation counts (product code, coordinator 2026-12-09)

- `accounts/adapter.py`: `AccountAdapter.add_message` renders allauth's message templates without
  the request, then hands the text to allauth's own `add_message`.
  - allauth used a RequestContext, which ran every context processor, including the sidebar's
    `my_items.nav_counts`, on each sign-in just to render the portal's "signed in" message, which
    is empty and so was thrown away.
  - Every allauth message template takes its values from the message context, so the text is
    unchanged. A missing template is still ignored, a plain `message=` still goes straight through,
    and headless requests are still handled by allauth.
- Measured:
  - The authenticator-code POST that signs in went from **164 to 78 queries**.
  - Three persona files (1,338 scenarios, `-n 4`) went from **187 s to 146 s (−22%)**.
  - Across the persona suite (about 12 to 14 minutes on Bruce) that suggests 2 to 3 minutes saved.
  - Every real sign-in is lighter too.
- `accounts/tests/test_signin_message.py` (7 tests):
  - The sign-in POST calls no `nav_counts` and stays within 110 queries. It fails against the old
    adapter.
  - Five message templates keep their text, and the portal's empty "signed in" message adds nothing.
  - A plain message is still added and a missing template is still ignored.
- Ran: all of `accounts/`, the persona sign-in, stronger sign-in and access scenarios, and the
  fresh-resume tests. 865 passed.

#### Risks

- If worksteal's first split changes in a later xdist, the failures still run early (they are
  first in the order), just not at once on every worker. The test pinned to xdist's algorithm would
  show it.
- A failure list from a run that crashed mid-way is kept. That only affects order.

## Appendix: HANDBACK_approval_rules.md (verbatim)

### Handback: b086 Approval rules (D181), release 0.87.0

#### Round 2 (owner answers, 2026-12-08 evening)

- **Merged** the updated origin/claude/integ-0860 (now with D184-D186). No new migrations; conflicts only in docs (decisions order D183-D186 then D181; sysadmin manual bank step).
- **Answer 1 (waits kept)**: rows 3 (24 h), 14 (72 h), 15 (24 h notice) and 19 (7-day notice) keep today's wait or notice as starting values (as built).
- **Answer 2 (High restores two people)**: the starting values are Medium's and Low's. At High, these rows keep what applied before 0.87.0 (`_entry(..., high_before=True)`, `Entry.start_levels`): 1 accounts.mfa_reset, 2 accounts.recovery_shorten, 9 community.person_merge, 12 keys.bank_connection, 13 keys.stripe_change, 14 keys.pin_move, 15 keys.service_change, 16 server.guarded_task, 17 server.backups_fewer, 36 books.reopen, 38 books.basis, 39 books.start_history, 40 books.opening_correction, 43 ledger.interfund. All were two-person before. At High their notices from 0.87.0 are off (none before). Rows 6, 18, 19, 53, 55 and the loosening row keep the owner's values at every level (they touch no money, keys or server secrets).
- **Overrides and level changes** (unchanged from before 0.87.0): the value in force is the newest value the board recorded on Approval rules; with none, the current level's preset. Switching the level changes every setting the board has not recorded; a recorded override stays until changed on the page (or by "Apply a preset", which records the preset's values with the same tighten/loosen rule). Test: `test_a_recorded_value_survives_a_level_change`.
- **0.86.0 privacy setting registered**: row `requests.household_private` ("Change whether board members and staff see their own household's private requests", Communications), default one board member, no wait, fresh check on, at every level. Enforced in `community.set_rule` (fresh via the row) and `core.rule_guard._check_privacy`: with "one who did not start it" or a notice it goes through delayed kind `rules.household_private` (Handler names the row); either direction counts as a change. Persona variant added. No other new elevated action in integ-0860.

#### 0.87.0 update (first pass, 2026-12-08)

**Base.** origin/main (0.85.0) merged, then origin/claude/integ-0860 (0.86.0 integration, not yet released). Core migration renumbered `0038_approval_rules` -> `0041_approval_rules`, depending on `core/0040_environmentappearance`; no other app migrations. D181 kept (integ-0860 reserves it for this branch; its D182/D183 untouched). Conflicts resolved: mail hold (main's D178 always-fresh open kept), fresh-check registry (both), Setup guide guard tests (both), docs (both; D177's authorization bullet now says the sole-board fallback is the row's `fallback_sole`). Old helpers used by 0.85.0's persona suite (`security_level.credential_needs_second`, `2 if threshold`) re-pointed to the registry.

**Owner's starting values** (`docs/reviews/approval-rules-owner-choices-2026-12-08.md`, copied with the inventory into `docs/reviews/`). Each answer is the row's default at **every** security level (`_entry(..., start={...})`; what applied before is kept in `Entry.before` and drives the "Below the rule that applied before" warning, never a refusal). The page marks them "starting value". "Keep as today" rows are unchanged (level presets as before).

| # | Row (key) | Starting value now enforced |
|---|---|---|
| 1 | accounts.mfa_reset | one board member (fresh) |
| 2 | accounts.recovery_shorten | one board member (fresh) |
| 3 | accounts.new_method_confirm | one who did not start it (already); 24 h wait kept |
| 6 | accounts.login_remove | one board member + 7-day notice from the proposal (new `notice_from_start`; lapse 7 days after the notice) |
| 9 | community.person_merge | one board member (fresh) |
| 12 | keys.bank_connection | one board member (sysadmin's change applies with page-level fresh check, board told) |
| 13 | keys.stripe_change | one board member |
| 14 | keys.pin_move | one board member; 72 h wait kept |
| 15 | keys.service_change | one board member; 24 h notice now at every level (was: High a second board member) |
| 16 | server.guarded_task | one board member |
| 17 | server.backups_fewer | one board member + 7-day notice (was 48 h) |
| 18 | security.lower | one board member + 7-day notice |
| 19 | security.window_longer | one board member (its 7-day notice kept) |
| 29-31 | capital.approve / change_order / insurance.settlement | one who did not start it (already, D181 fix) |
| 36 | books.reopen | one board member + 24 h notice from the request, fresh |
| 38 | books.basis | one board member + 7-day notice from the proposal, fresh |
| 39 | books.start_history | one board member (fresh) |
| 40 | books.opening_correction | one board member + 24 h notice from the correction, fresh |
| 43 | ledger.interfund | one board member + 24 h notice from the proposal, fresh |
| 53 | inbox.address | one board member (fresh) |
| 55 | agenda.reply | one board member (fresh now on) |
| - | approval_rules.loosen | like row 18: one board member + 7-day notice (a sysadmin's proposal still needs a board member) |
| all others | | keep as today |

Row 27 (write, void or clear a disbursement check) is an own-matter rule only (D66): no row, unchanged. **All 57 rows map**; none unmapped.

**New mechanics (`core/approval_rules.py`).**
- `alone()` grants the row's own "one board member" only when the row's fresh check passes (request None = trusted server code) and, for `notice_from_start` rows, once the notice from `started_at` has ended; `notice_ends`, `notice_waiting`, `announce_notice` (board emailed at the start), `refusal(..., request=, started_at=)` says from when / to confirm it's you.
- `record_alone` now emails the board ("Done by one person: <rule>", on commit, by name) for every rule-based or escalated one-person completion; setup mode/sole board keep their own records.
- Sites updated: `ledger/books/periods.py`, `ledger/books/basis.py` (proposer may now agree after the notice), `ledger/books/opening.py`, `ledger/interfund.py` (proposer approve after notice), `accounts/suspension.py` (removal; `lapse_after`, `proposer_may_approve`, `removal_terms`). Pages: close, basis, opening corrections, loan, Suspended logins show the starter the date and an approve button once the notice ends (template tags `starter_may_finish`, `notice_words`).
- Approval rules page: "starting value" badge; subtitle says one-person completions need a fresh check, are recorded by name and emailed.
- Guard: `test_every_row_with_a_fresh_setting_is_enforced_by_its_site`; the existing bypass/elevation guards still pass with main's and integ's code.

**Rules text.** CLAUDE.md (7.9 KB): Authorization and Security bullets say two-person, key and server-secret rules follow the Approval rules page with the starting values doc; new "Elevations" rule (every new elevated action registers in the registry with a guard test). Detail and the old key wording moved to `docs/claude/security.md` (new section "Approval rules: the owner's starting values"); `authorization.md`, D181 addendum in `docs/decisions.md`, `docs/manual/board.md`, `docs/manual/sysadmin-setup.md` (key approval table, Stripe/SimpleFIN steps, assisted reset), Setup guide security step text (`community/setup.py`, `_security_step.html`).

**Persona suite.** New variant kind `approval:<row>.<setting>` (`regression/scenarios/variants.py`, applied through the registry, read back). People-setup scenarios declare and walk `approval:accounts.recovery_shorten.approvers` and `approval:community.person_merge.approvers` (one/other) crossed with setup mode and level; the shorter-wait and merge scenarios assert the "one" path (fresh, ApprovalRuleUse by name, board email) and the "other" path.

**Tests (this pass, local Postgres 16, own DBs `hoa_b086`/`hoa_integ`, xdist).**
- `regression/run.py --stage ci`: pass 14/14.
- `regression/run.py gate` (paths: approval rules, suspension, books, finextras, people-setup scenarios): lint, migrations (no changes) and secrets PASS; its single-process test step was stopped by my 40-minute limit (not a failure); the same tests pass under xdist below.
- core, ledger, comms, governance, documents, operations (11,170 tests) + regression/scenarios, community, accounts, payments (9,584): all pass after fixes except these, each also failing on integ-0860 itself (checked in a worktree of origin/claude/integ-0860): `ledger/tests/test_statement_send_period.py::test_a_year_from_the_box_is_reviewed_then_sent`; 26 persona scenarios in comms_inbox (inbox off 404, seller statement), bank_payments and variants_finance_notices (how to pay by check/online), ops_vendors (town line), owner_comms_083 (paper statements); `community/tests/test_logo.py::test_the_default_leaf_logo_is_used_until_one_is_uploaded`; `regression/scenarios/test_catalogue_guard.py` (integ's color_schemes_086 and four other catalogue files have no persona scenario).
- New: `core/tests/test_approval_rules_start.py` (owner's 57-row table to rows at every level, notices from the start, fresh check, board email by name, still adjustable, every fresh setting enforced at its site). The fresh-setting guard found 8 rows whose "fresh check" setting nobody read: contract, capital project, change order, insurance settlement and owner communication approvals now call `require_fresh` (off by default, so no behavior change); check signatures, autopay review and the petty cash count no longer offer a fresh setting.
- Older tests that walk the two-person path now pin the rows they walk to the pre-0.87 defaults (`core/tests/approval_before.py`, monkeypatched registry, no DB rows); persona scenario names and parameters kept for stable IDs, new scenarios added for the "one" value.

**Not done / open questions for the owner.**
1. (Answered: waits kept.)
2. (Answered: High restores two people on the 14 rows above.)
3. (Done in round 2.) The 0.86.0 inbox-privacy setting ("board members living at the home see a co-owner's private request", `claude/b086-inbox-privacy`) is not in integ-0860, so it is not registered; when it lands, add a row (the guard tests will name its file if it compares a starter with the actor). No other new elevated action found in integ-0860 (color schemes, compact PDFs, delivery choice, phone codes, one inbox: none needs a second person).
4. Catalogue entries still need IDs (proposed in `HANDBACK_approval_rules_ids.yaml`: UNIT-19300.., MAN-730..734).
5. `community/tests/test_config_transfer.py:32` fails ruff E501 on integ-0860 itself (not this branch).

Proposed CHANGELOG lines (0.87.0, Features): "Approval rules: every action that needs a second person, a notice or a wait has its own setting on Settings → Approval rules, starting at the owner's chosen values; stricter at once, looser after a 7-day notice; one-person steps need a fresh check, are recorded by name and emailed to the board (D181)." "Reopening a month, an opening correction and a loan between funds (24 hours), and removing a login, the reporting basis, fewer backups and lowering the level (7 days): the one who started it may finish it after the notice unless another board member declines."

---

#### Earlier pass (0.83.0 base)

Branch `claude/b086-approval-rules` from origin/main (0.83.0). No VERSION, CHANGELOG.md, CLAUDE.md, regression/ids, regression/manual.yaml or RUNS.md edits. Migration `core/0038_approval_rules` (b084 also uses 0038: renumber at integration). Not yet rebased on 0.84.0 (D177): see "Rebase notes".

#### What it does
- **Registry** `core/approval_rules.py`: 58 rows, one per action of the two-person inventory (56 of its 57; the 57th, "write, void or clear a disbursement check", is an own-matter rule only), plus "Loosen an approval rule" and the post-recovery lock. Each row has a key, area, plain name, what it guards against, the allowed values, and defaults per level. Settings:
  - approvers (+ `approvers_over` at or above a money amount);
  - the amount (still the cited governing rule);
  - wait or notice;
  - fallbacks (setup mode, sole board member, starter after N days);
  - fresh check and its window.
  Rows that were floors are flagged `was_always_two`.
- **Storage**: append-only `core.ApprovalRuleChange` (newest per key and setting wins; none means the level's default) and `core.ApprovalRuleUse` (a step completed by one person because a row allows it). Both have DB triggers in the migration and are added to keep_config, maskcopy and config import. Audit `approval_rules.changed` / `.loosening_proposed` / `.completed_alone` (key, setting, basis and ids only). The board is emailed on every tightening and at every step of a loosening.
- **Enforcement**: every site reads its row through `alone` / `fallback` / `approvals_needed` / `needs_second` / `starter_may_approve` / `wait_hours` / `require_fresh` / `propose` / `record_alone`. `core.delayed.Handler` gains `rule_key`, and `delayed.propose` and `agree` use the row's fallbacks and fresh check. `fresh_mfa.is_fresh` and `require` accept a row's own window (`seconds=`). `ALWAYS_TWO` and the `security_level` helpers are removed (`vendor_approvals_needed`, `communication_approvals_needed`, `disposal_two_people`, `close_note_needs_agreement`, `credential_needs_second`, and the delay constants). Key changes: `credentials.board_terms`, `rule_for`, `pin_words`, `change_rule_words`. Server tasks: `browser_ops`.
- **Page**: `approval_rules` (Settings, board) and `server_approval_rules` (Server sidebar, sysadmin). Rows are grouped by area. Each shows today's value, "From the <level> preset" or "Recorded by the board", "differs from <level>", the risk sentence, and warnings ("below the old rule" or "looser than the preset"). There is one form per row (amounts in dollars), preset buttons, waiting loosenings with Agree and Cancel, and the history. The own-matter rule is shown as fixed. The Security level page and the setup wizard's security step now summarise the rules and link here instead of the always-two list.
- **Who changes what**:
  - Tightening: board or sysadmin, at once (it cancels a waiting loosening of the same setting).
  - Loosening: through the row `approval_rules.loosen`. By default a different board member agrees, both with fresh checks, then a 7-day notice any board member may cancel. A sysadmin's proposal always needs a board member's agreement. In setup mode one board member does it alone.
  - A preset applies High, Medium or Low per setting under the same rule. Inside a row, a notice dropped together with a stricter approver is part of the tightening.
  - The manager, owners, auditors and ARC reviewers are refused (`approval_rules.view` and `.change` belong to the board and sysadmin).
- **Amounts**: an amount changed on Community settings is governed by the same loosening rule (`rule_guard.check` hands approval amounts to `approval_rules.guard_threshold`). Behaviour change: raising one at Medium or Low used to be a 24-hour notice and is now the 7-day loosening path by default. `rules.loosen` stays for the other controls (ARC votes, anomaly checks, recovery waits) and reads its own row.
- **Owner decisions applied**:
  - The MFA reset can be set to "one board member" on the page; the default is unchanged.
  - The post-recovery lock (`accounts.recovery_lock`, 0 switches it off, which also lifts locks in progress) and the 72-hour pin-move wait are adjustable rows with "was always two" warnings.

#### Inconsistencies fixed (inventory section "Inconsistencies noticed")
1. **Capital projects** exclude the board member who created the project, and **insurance settlements** exclude the one who recorded the offer, unless the row is set to "one board member" (`operations/capital_projects.py`, `operations/insurance_claims.py`).
2. **Start the books from history** asks for a fresh check on ask and confirm (`ledger/books/start_history.py`; row `books.start_history` fresh on).
3. **Stripe and bank connections** behave the same when no other board member has a second factor: a bank connection's key change (SimpleFIN or a Stripe financial account) completes alone, recorded, as Stripe's does. It follows the row's sole-board fallback (`core/credentials.py` `save`).
4. **Setup guide reimbursement skip text** now says the security level's amount still applies (`community/setup.py`).
5. **Wording**:
   - Vendor activation says "never the board member who sent the link" (`security_level.PRESET_WORDS`, sysadmin manual).
   - The key rule names every service it covers. Keys and connections states the rule in force per service (`credentials.change_rule_words`, `pin_words`; `templates/core/keys_service.html`).
   - The test-box comment is corrected.
6. **Thread anonymity**: switching it off, and agreeing to it at High, asks for a fresh check (`comms/thread_anonymity.py`; Handler `agree_needs_fresh`). This is the one fix that adds a step at Medium and Low: one board member switching it off now needs a fresh check.

The defaults test (`test_defaults_equal_the_old_behaviour`) lists exactly these as its exceptions.

#### Tests
- New: `core/tests/test_approval_rules.py` (61 tests) covers:
  - inventory coverage and row completeness; every row read by a site; the bypass guard (grep); every notice kind names its row; escalation rows pass `started_at`;
  - defaults equal an independent "before" table at all three levels; thresholds; the old helpers' answers; former floors the same at every level;
  - each setting enforced across areas (accounts, people, keys, money, books, comms and vendors, security): one, one-not-the-starter, two, notice and cancel, amount, setup fallback on and off, escalation, fresh on and off and window;
  - tighten and loosen permissions for board, sysadmin, manager, owner, auditor and ARC reviewer; the loosening path, cancel, a tightening cancelling a loosening, the sysadmin path, the self-governing row, setup mode, presets, Community settings; append-only;
  - warnings; audit metadata; both pages for each role; POST from the page; amounts in dollars; menus; the Security level page.
- Also: `test_setup_wizard_guard.py` (the security step links Approval rules), `test_rule_guard.py` (re-pointed to a non-approval control, plus the approval-amount case), `test_url_matrix.py` (both pages, role matrix), `test_security_level.py` and `test_inbox_first_d171.py` (removed helpers, new wording).
- `python3 regression/run.py --stage ci`: pass (14/14). Full pytest for core, accounts, community, ledger, payments, operations, comms, governance and documents (`-n 4`): 13880 passed, 6 skipped, 5 failed. Of the 5:
  - one was a British spelling in this branch, now fixed;
  - four pass when run alone (`community/tests/test_config_transfer.py`, 3 tests: chart of accounts `DoesNotExist`; `accounts/tests/test_phone_signin.py::test_the_client_posts_to_verify_with_a_timeout_and_no_redirects`: Twilio stub "held"). They also failed in the first parallel run and touch nothing this branch changed, so they look like ordering flakiness under xdist, possibly present on main too.
  Existing tests updated for the new behaviour:
  - the demo data's capital project and insurance offer are approved by board members other than the one who started them;
  - the start-from-history tests now expect its fresh check;
  - the thread-anonymity agreement passes a fresh check;
  - tests that patched `setup_mode.may_act_alone` patch `approval_rules._setup_alone`;
  - ALWAYS_TWO assertions check `was_always_two`;
  - menu lists include Server → Approval rules (after Error reports);
  - Community settings shows a waiting approval-amount loosening on its row.

#### Docs
- D181 in `docs/decisions.md`.
- `docs/claude/security.md` (the D111 bullet), `docs/claude/authorization.md` (D111, the new D181 bullet, D112, merges, suspension) and `docs/claude/finance.md` (former ALWAYS_TWO mentions).
- `docs/manual/board.md` (new "Approval rules" section), `docs/manual/sysadmin-setup.md` (level table, the approval rules paragraph replacing "always two"), `docs/manual/security.md`, `docs/manual/finance.md`.
- No page names a script or command (D117).

#### Proposed CLAUDE.md wording (Authorization bullet; 11 bytes shorter, 8172 bytes)
Replace
"two-person rules follow the security level (`core/security_level.py`, D111; its always-two floors are code) and, in initial setup mode, one board member with a fresh second factor completes them (`core/setup_mode.py`, D112; never own matters)."
with
"two-person rules, notices and waits are rows of `core/approval_rules.py` (D181; D111 levels are presets; setup mode D112 a fallback), read by each site and shown on Approval rules; any new one adds a row; only own matters are fixed."
(If b084's sole-board wording lands first, write "setup mode D112 and sole board member D177 are fallbacks".)

#### Enforceable for every new feature (coordinator, owner 2026-12-08: "any new feature should add to this Approval Rules page")
- `test_a_new_elevation_must_read_its_approval_rule` fails, naming the file, when a service compares the one who started something with the actor (`proposed_by_id == actor.pk` and similar) without reading `core.approval_rules`. Pages and six named non-elevations are exempt, each with its reason.
- `test_no_enforcement_site_bypasses_the_registry` catches `setup_mode.may_act_alone`, `delayed.propose`, the removed level helpers and constants, and `2 if threshold`.
- `test_every_approval_amount_is_a_row`: every governing rule named `*_approval(s)_cents`, `*_signatures_cents` or `*_review_cents` must be a row's amount.
- `test_every_row_is_on_the_page_with_its_risk` and `test_every_row_has_a_persona_walk_variant` (`regression/approval_rules_variants.yaml`, one variant per row).
- Not caught by the guard: "fresh check plus approval" pairs written without a starter comparison. Review still needs to look for those.
- New section "Adding an elevated action" in `docs/claude/security.md`.
- CLAUDE.md: it is 8183 bytes, and a separate "Rules for every change" line (about 190 bytes) would pass the 8 KB limit. The Authorization wording below carries the rule instead ("any new one adds a row") and is 11 bytes shorter than today's. If you prefer a separate line, this is it, and something else must be trimmed: "- **Elevations**: anything needing a second person, notice or wait is a row of `core/approval_rules.py` read by its site, shown on Approval rules (`docs/claude/security.md`, D181)."

#### Rebase notes (0.84.0, D177)
- `approval_rules._sole_alone` already imports `core.sole_board` when it exists.
- After the rebase:
  - `setup_mode.may_act_alone` (b084 makes it ask the sole board rule) is no longer called by any site. Sites go through `approval_rules.fallback`, which checks setup mode and the sole board member separately, each gated by its row setting (`fallback_setup`, `fallback_sole`).
  - `setup_mode.record_alone` records `basis=sole_board` itself.
  - b084's own-matter changes (`conflicts.own_matter` false for the sole member) are untouched here.
- Check `approval_rules._setup_alone` against b084's `setup_mode._board`, the `SoloApproval.basis` labels, and that `setup_mode.alone_words` is used where pages show "approved alone".
- Migration numbers: both use 0038.
- 0.84.1 (D178, "Make this the production site", and opening mail with the held-mail review): when it lands, add rows for it (a sysadmin with a fresh check plus a board notice → a row with `fresh` and a `wait` notice), and fold its checks into `approval_rules`. The guard tests will name its files if it compares a starter with the actor.
- At 0.85.0: re-run the guard tests to catch any new two-person site.

#### Persona suite
`regression/scenarios` is not on main, so no scenario entries were added. Suggested variants for the persona walk, one per setting:
- MFA reset at "one board member";
- invoice at "two board members" below the amount;
- disposal notice cancelled;
- the security level lowered with a 48-hour notice;
- setup-mode fallback off;
- sysadmin nomination escalated after 3 days;
- fresh check off for MFA reset start;
- a sysadmin's loosening agreed by a board member;
- High preset applied, then Low proposed and cancelled.

#### Known limits and follow-ups
- "Two board members" is offered only where the records already hold two approvals: invoices, contracts, disbursements, reimbursements, capital projects and change orders, insurance, vendor activation, owner notices, key changes, the pin move, check signatures. Single-decision records (write-offs, plans, books steps and others) offer one or one-who-did-not-start-it.
- Notices (`core.delayed`) hold one agreement at most, so delayed rows offer one or other.
- The new-method confirmation and the disputed phone vote have a fixed approver (their "one" would be the person's own matter). Only their wait and fresh check are settings.
- Keys and connections and server tasks keep their page-level fresh check (D93, D136), so their rows have no fresh setting.
- Escalation applies where the step is decided after it was started. The rows completed at proposal (interfund, charge-back, journal entry, basis, Stripe difference) offer none.
- Restore from a backup and releasing a legal hold stay one person (inventory items 7 and 9 were not asked for).
- Catalogue entries (`regression/catalogue`) are not added because they need the IDs. IDs and manual checks are in `HANDBACK_approval_rules_ids.yaml`.

## Appendix: HANDBACK_ses.md (verbatim)

### 0.87.0 Amazon SES and the email usage counter: handback

Branch `claude/b087-brevo` (name kept as asked; from `origin/claude/integ-0860` a6d5c55). Owner (2026-12-08): first "Build Brevo as an alternative to SMTP2Go", then "switch to SES and add the counter". The Brevo build was committed as WIP (580a117) and then removed: nothing Brevo-specific remains; its provider-neutral parts are kept. VERSION, CHANGELOG.md, regression/ids/*, regression/manual.yaml and RUNS.md are untouched.

Migration: `comms/migrations/0050_ses_usage.py` (EmailProviderState: `ses_production`, `ses_sending`, `ses_daily_quota`, `ses_account_at`; EmailDelivery.kind gains `rejected`; new `EmailUsageNotice`), depending on `0048_test_phone`, the newest on integ-0860. If the inbox-privacy branch's `0049_*` lands first, point this dependency at it (or add a merge migration); nothing depends on 0050. Grants for the new table come from the usual post_migrate grant.

#### Proposed changelog lines (0.87.0, MINOR)
- Amazon SES is a third way to send the portal's email, beside an SMTP server and SMTP2Go (still the default, unchanged). A sysadmin enters the AWS region, access key, configuration set and report queue on Keys and connections; they are tested with calls that send nothing. Email goes through SES exactly as the portal builds it (the branded HTML, the logo and the reply addresses unchanged). Delivery, bounce, complaint and reject reports are read back from an SQS queue every five minutes (no webhook, no bounce mailbox), as with SMTP2Go: bouncing addresses show on the person page and My profile, a bounced official notice asks for a paper copy, and System status, the health check and the setup guide show SES, including whether it is still in SES's sandbox and SES's own daily quota.
- Keys and connections and the setup guide show SMTP2Go and Amazon SES as alternatives with a one-line comparison. Switching is an email key change (the approval rules' email row); the previous provider's reports keep being read for a week after its last message, so no delivery report is lost.
- Email usage counter, for every provider: System status shows how many emails went today and this month (community time) against a daily and a monthly limit (by default the provider's own figures: SMTP2Go 200 a day and 1,000 a month, SES its quota). At 80% and again at 100% the board is emailed once for that day or month and sysadmins see an Email usage warning on their dashboard. Nothing is ever stopped or delayed. A board member or a sysadmin changes the limits (System status, or Community setup → Server warnings).
- Docs: the SES set-up (domain verification with Easy DKIM and a custom MAIL FROM, SPF and DMARC as SES shows them, the configuration set, SNS topic and SQS queue, a least-privilege IAM policy, production access) in the sysadmin manual; server fallback `set-ses.sh` and `manage.py check_ses`.

#### What was built
- `comms/aws_sigv4.py`: a ~90-line SigV4 signer (standard library), tested against AWS's published example (signing key and signature match exactly). Chosen over botocore: no new dependency, no requirements change (which would move CI to GitHub's runners, EXP-001), and the portal needs four calls only.
- `comms/ses.py`: SES v2 `SendEmail` with Raw content (`email.<region>.amazonaws.com/v2/email/outbound-emails`), every recipient in `Destination` (Bcc never in headers), the configuration set, a `kind` tag; `MessageId` on `OutgoingEmail`. `GetAccount` (sandbox, sending paused, 24-hour quota) and SQS `GetQueueAttributes` as the harmless test. SQS JSON protocol for `ReceiveMessage` / `DeleteMessage` on `sqs.<region>.amazonaws.com`. Only those two hosts for the configured region, https, redirects refused, `SES_TIMEOUT`. Failure codes with plain words: not_configured, bad_region, bad_key, bad_secret, bad_config_set, bad_queue, auth, sandbox, sender, config_set, paused, quota, rejected, too_large, rate_limited (429 / Throttling), server, network, protocol, bad_host; rate_limited/server/network transient (the same `EMAIL_RETRY` as SMTP2Go). Report parsing: SNS envelope or raw delivery, `eventType` or `notificationType`; Delivery, Bounce Permanent (hard) / Transient (soft), Complaint (spam), Reject (`rejected`, recorded for the message, never a bounce).
- `comms/email_api.py` (provider-neutral, from the Brevo work): `EmailApiError` (Smtp2goError and SesError subclass it), `Event`, `selected()`, `module()`, `TAIL_DAYS`. Every caller asks it instead of naming SMTP2Go: core/email.py (backend, envelope, failure words), comms/delivery.py, core/health.py, core/provider_checks.py, comms/bounces.py, the wizard line. All 39 SMTP2Go tests pass unchanged.
- `comms/delivery.py`: `_read_window` (SMTP2Go, unchanged behavior) and `_read_queue` (SES: up to 20 receives of 10; store, then delete; a non-SES message dropped; one that fails to store stays and the rest go on); GetAccount at most hourly into EmailProviderState; `providers_to_read()` = the chosen provider plus any other with saved keys and a send in the last 7 days (switch tail; a tail failure is logged, not the chosen provider's health); `ingest(..., provider=)` trusts only that provider's recorded ids and their recipients; audit `comms.delivery_read` carries `provider`; System status card adds SES account and usage.
- `comms/usage.py`: the counter (sum of recipients of accepted `OutgoingEmail`, held mail excluded, community time zone), limits (rules `email.daily_limit` / `email.monthly_limit`, Server warnings, 0 = provider figure), `check()` in `poll_email_activity` for any provider (once per period and threshold via the unique `EmailUsageNotice`; board emailed through `core.delayed.tell_board`; audit `comms.email_usage_warned`), `my_items()` for sysadmins, `set_limits()`. Policy `email.usage_limits` = board + sysadmin (role map, permission matrix updated); `community.services.set_email_limits` (audited `community.rule_changed`); view `email_limits` (POST, in the URL matrix) and the form on System status. Sending never reads the counter (tested).
- Keys and connections: service `ses` (region, key ID, secret, configuration set, queue URL, sender), `approval=True`, `method="ses"`, endpoint = region/key ID/queue; format checks before any call; tester stores the account state; removing the in-use provider's keys names whichever alternative is ready; `EMAIL_API_COMPARISON` on the overview, both API service pages and the wizard line (no prices).
- Settings, `.env.example`, `docker-compose.yml` (`SES_SECRET_ACCESS_KEY` only for web and worker, `SES_SECRET_ACCESS_KEY_SET` shared), config export (`KEY_SERVICES`), wizard server step and Server warnings step text, page search ("ses amazon aws"), `clear_portal_keys` help, feature text, ARC/meeting "delivery is reported only with SMTP2Go or Amazon SES".
- `infra/poc/set-ses.sh` + `check_ses` (parity with set-smtp2go.sh; it cannot check before saving because SigV4 in bash is impractical, so it saves only its own keys, checks from the portal and puts them back on failure). `test_env_helper`'s one-owner-per-key rule allows exactly `EMAIL_PROVIDER` and `DEFAULT_FROM_EMAIL` to be written by both email-provider scripts.
- Simulation: `FakeSes` (SES + SQS) in regression/simulation/fakes.py, installed with the others; `SIM_EMAIL_PROVIDER=ses` runs the simulation through it (default stays SMTP2Go).
- Persona suite: functions `email.ses_key`, `email.ses_delivery`, `email.usage_limits` (matrix + `regression/scenarios/test_email_ses_087.py`); catalogue `email_ses_087.yaml`, `email_usage_087.yaml`.
- Docs: comms.md (SES, SES DNS + IAM, usage counter), deployment.md (outbound 443 adds `email.<region>.amazonaws.com` and `sqs.<region>.amazonaws.com`; set-ses.sh), security.md, development.md, sysadmin-setup.md 5.2 (full SES set-up, IAM policy, production access, email limits; health table), feature-index.md, runbook.md, infra/poc/README.md.

#### Tests (own database names, set inline)
- `python3 regression/run.py gate comms/tests/test_ses.py comms/tests/test_email_usage.py core/tests/test_keys_ses.py regression/scenarios/test_email_ses_087.py`: lint, migrations and tests passed (2127 passed). Secrets failed on AWS's published SigV4 example secret in the signer test (commit 83d28e4); fixed by an exact-value entry in `.gitleaks.toml` (the file's rule: published values only). The gate scans with main's `.gitleaks.toml`, so it still reports it until this branch's config reaches main; gitleaks with the branch's config finds no leaks.
- `python3 regression/run.py --stage ci`: 14 passed, 0 failed (after `# nosec B105` on three false positives).
- Every test mentioning SMTP2Go, EMAIL_PROVIDER, email_api or EmailProviderState, all comms tests, keys/credential/provider tests (76 files): 2037 passed, 1 skipped; the 3 failures found (keep_config classification of `EmailUsageNotice`, two provider-check tests patching the renamed helper) are fixed and re-run green.
- New files and the persona file: test_ses.py, test_email_usage.py, test_keys_ses.py, test_email_ses_087.py all pass.
- Pre-existing, not this branch: `regression/scenarios/test_catalogue_guard.py::test_every_catalogue_file_has_a_persona_scenario_or_a_reviewed_reason` fails on integ-0860 for six 0.86.0 catalogue files (color_schemes_086, compact_pdfs_086, friendly_wording_086, one_inbox_086, phone_codes_086, ui_wording_086). This branch's two catalogue files are mapped.

#### Proposed manual checks (MAN-750..755; add to regression/manual.yaml)
- MAN-750 ses with a real account: on the test system a sysadmin enters the association's real SES values (Test passes: sandbox or production and the quota shown, nothing sent), chooses SES, sends a test email from System status; it arrives with the branded HTML and the logo, System status shows "Amazon SES (HTTP API)", a last send and within 10 minutes a last read of delivery reports; the board got the key-change email. This also confirms the AWS request/answer shapes this build could not read from AWS's docs.
- MAN-751 ses domain verified: the Easy DKIM, MAIL FROM (MX, SPF) and DMARC records SES shows are published; the test email's headers show spf=pass (MAIL FROM), dkim=pass, dmarc=pass.
- MAN-752 ses bounce: send a portal email to SES's bounce simulator (`bounce@simulator.amazonses.com`, from a test person record) or a fictional dead address; within 15 minutes the report leaves the SQS queue and the address shows as bouncing on the person page and My profile.
- MAN-753 ses sandbox: before production access System status says Sandbox and the wizard says so; after AWS grants it, within the hour it says Production access with the new quota.
- MAN-754 switching keeps the old reports: with SMTP2Go in use and a recent send, switch to SES (the email-key rule applies); a bounce for the SMTP2Go message still arrives in the next reads.
- MAN-755 usage warning: set the daily limit just above today's count on the test system, send until 80%; the board gets one email, the sysadmin's dashboard shows the Email usage check failing, a later send that day sends no second email, and every email still goes.

#### Open questions / notes
1. AWS's documentation could not be reached from the build environment: the SES v2 `SendEmail` (Raw), `GetAccount`, SQS JSON protocol and SES event shapes follow AWS's published formats from memory (the SigV4 signer is checked against AWS's published example). MAN-750/752 are where the owner confirms them.
2. The counter counts recipients (as providers count quota), not messages. SMTP2Go's 200/1,000 defaults are its free plan as the owner described; the owner can set their own figures.
3. The brief said "a dashboard/My items line for sysadmins": a sysadmin has no My items page (403), so the sysadmin's line is a health check, "Email usage", which fails at 80%+ of a limit and shows on the sysadmin's dashboard and System status (with the usual health alerting to sysadmins). The board is warned by email only. Say if the board should also get a dashboard line.
4. set-ses.sh saves before checking (see above); the SMTP2Go script checks first with curl.
5. The 7-day report tail needs the previous provider's keys to stay saved: the provider's Keys and connections page warns "Keep these keys until <date>" while its reports are still read (and the manual says so). Refusing the removal was not built (coordinator: OK).
6. A Reject is shown as "Bounced" on the record's delivery status (not delivered); no address is marked.
7. 0.87.0's Approval rules page: SES is registered exactly like SMTP2Go (`approval=True`, an email `method`), so it follows the email row as long as that change keys off `service.method` / the email services rather than a hard-coded `"smtp2go"`.
8. Brevo-specific notes from the coordinator (restricted key, authorized IPs) no longer apply after the switch; nothing Brevo-specific is left in the code or docs.

## Appendix: HANDBACK_docs_walks.md (verbatim)

### Handback: B087 docs and persona walks (branch `claude/b087-docs-walks`)

Base: `origin/main` v0.86.0 (583aa31f). No product code changed: no walk found a product bug.
The integrator edits VERSION, CHANGELOG.md, `regression/ids/*`, `regression/manual.yaml` and
RUNS.md from the lists below; the proposed IDs are in `HANDBACK_docs_walks_ids.yaml`.

#### 1. Persona walks (`regression/scenarios/test_walks_087.py`, 121 tests)

Eight new functions in `matrix.FUNCTIONS`, each with its `DECISIONS` entry (every persona
allowed, refused or n/a with a reason). They use only the shared world's savepoints: no committed
test.

| Function | Catalogue | Walked |
|---|---|---|
| `arc.neighbor_import` | arc_neighbor_import_084 | each board member uploads, checks (counts) and imports; neighbors written; counts-only audit; export audited; manager, sysadmin, auditor, ARC reviewer, committee chair, owner, tenant refused at every step (403, nothing changed); a visitor sent to sign in |
| `server.make_production` | production_switch_178 | the sysadmin's request (task, hold switched on, audit by setting name, every board member emailed, no owner); wrong word and demo data start nothing; board, treasurer, manager, auditor, owner refused; 404 on the test box and once live; after the switch the testers are cleared (audited by count) and the board is told how to open mail |
| `mail_hold.held_review` | production_switch_178 | each board member reviews what the hold kept, sends one chosen message (released, delivered), the other is discarded; audit without subject or address; manager, sysadmin, auditor, owner never see or open it |
| `board.sole_member` | sole_board_084 | three seats resigned: the president records a co-owner on their own home alone only with a fresh check (SoloApproval, audit, listed); with four members, or after removing the last colleague (90-day guard), refused even fresh; a seat for oneself refused; the next member gets "Done alone by the sole board member" in My items and acknowledges it; manager, sysadmin, auditor, owner gain nothing |
| `invite.welcome_letter` | welcome_invite_084 | each board member invites an owner without a login (the welcome letter: home, dues, one link, the "Create your Account" button, "Not sure this email is real?", no token or address in the audit, never another home); a household member gets the household letter without dues; a person with no home the short invitation; manager, sysadmin, auditor, owner, tenant refused with nothing sent |
| `signin.phone_codes` | phone_codes_086 | 13 non-elevated personas (committee members, owners of every shape, former owner, tenant, contacts) set up codes by phone (number usable from tomorrow; never in the audit); board, offices, manager, auditor, sysadmin, ARC reviewer: 404, nothing sent; an ARC role ended 10 days ago refuses, 31 days allows; the board's note on an invited person who becomes elevated; owners and the manager never read it. **Variants**: `feature:phone_signin` off/on and `mail_hold` not_production/held/open ("available after go-live" and the board's note under the hold) |
| `appearance.own_scheme` | color_schemes_086 | every login with a second factor sets its own mode and scheme (drawn on `<html>`), never another's, not audited; a bad choice, a visitor and an unenrolled login save nothing |
| `appearance.site_scheme` | color_schemes_086 | the sysadmin sets the site default (audited by setting name and environment; a person's own choice wins; the same value again writes nothing); board, manager, auditor, ARC reviewer, owner, tenant, visitor refused |

- `catalogue_map.yaml`: `baseline_b083` is now empty and `BASELINE_MAX = 0`
  (`test_catalogue_guard.py`); `color_schemes_086.yaml` moved from `not_persona` to the two
  appearance functions (the site default is a permission, not wording).
- Each of the six catalogue files gains a "Persona walk (B087)" feature whose `match` covers every
  new scenario (checked: 121 of 121 matched).
- `variants.py`: a `feature:` axis on a security feature (`features.SECURITY_FEATURES`, e.g.
  `phone_signin`) is now switched with the president's own signed-in session, whose second factor
  is fresh, as its page asks (it raised `FreshCheckNeeded` before; documented in the module).
- Mutation check (`python3 -m regression.scenarios.mutate --no-side-effects --functions <the
  eight>`): 12 mutants, 11 killed, 1 reviewed as equivalent and recorded in `DECISIONS`
  (`grant:mail_hold.open:manager`: the review page also requires a board seat,
  `comms/mailhold_views._board_member`). `signin.phone_codes` and `appearance.own_scheme` have no
  policy permission (eligibility and a personal display choice), so no permission mutants.

#### 2. Documentation refresh (roadmap item 1)

`docs/manual/{README,owners,board,manager,arc,finance,security,operations,sysadmin-setup,feature-index}.md`,
`docs/glossary.md`, `docs/claude/ui-navigation.md` brought up to 0.86.0: one Inbox (D179) with its
filters and "Turn into an owner question", private owner questions and "Share with my household"
(D184), one place for messages, emailed staff replies (D185), topic-address mail (D186), compact
letters and "Print on both sides" by default (D180), color schemes and Appearance (D182), one
delivery choice (D183), phone codes by role with the reasons and "available after go-live", the
production switch and held-mail review, the sole board member, welcome-letter invitations, Import
home neighbors, Server tasks "Set up"/"Run", Kind -> Type. Removed: "Owner questions and problems"
as a separate entry, "Ask the owner for more", the statement boxes, "Board tools", the colored
environment bar, the Approval rules page (not on main). Every bolded page, menu and button name
added was checked against the templates and `core/navigation.py`; owner menu paths follow
`OWNER_GROUPS` (My home, Votes and meetings, Documents, Community). No owner-facing manual names a
script or command.

#### 3. Findings (no product bug; for the owner or a later release)

1. **Wording, 0.86.0 CHANGELOG** (already released): "anyone without a board, office, manager,
   committee, auditor or sysadmin role can now choose sign-in codes by phone". The code
   (`policy.ELEVATED`) and the walk show ordinary committee members *may* use codes by phone; only
   the ARC reviewer role is elevated. The manuals and glossary now say "ARC reviewer". Proposed
   0.87.0 changelog line below.
2. `core/navigation.py` comments still mention the removed "Board tools" section (around line
   1832 and `_drop_board_tool_twins`), and describe Home change requests (ARC) and Violation
   notices as sub-pages of My requests (lines 324, 773): comments only.
3. The Setup guide's section is titled "People and sign-in" but its step is "People and access"
   (`community/setup.py:38`, `:209`).
4. `templates/core/server_tasks.html:26`: the links "Restore from a backup…" and "Disaster recovery
   test…" keep a trailing "…" (0.86.0 removed it from buttons; these are links).
5. `templates/community/my_profile.html:5` says "your directory and email choices" while the
   section is "Directory and emails"; `templates/mfa/index.html:17` "Get a code by text or phone
   call" vs the setup page's h1 "Get your sign-in code by phone".
6. `python3 regression/tools/us_english.py --check` flags three files already on main
   (`community/register_import.py` incl. the visible `CONFLICT_MAILING` "mailing address for post",
   `core/tests/test_update_log_task.py`, `arc/tests/test_signed_form_old_label.py`); not changed
   here (product code / tests outside this scope) — see the test results for whether
   `test_us_english` excuses them.

#### 4. Proposed CHANGELOG lines (0.87.0)

- Tests: the last four features that had no persona walk (Import home neighbors, Make this the
  production site with the held-mail review, the sole board member, the welcome-letter
  invitation) are now walked as every role, as are sign-in codes by phone by role and the color
  schemes; nothing is left waiting for a walk.
- Changed: the manuals and the glossary describe everything up to 0.86.0: the one Inbox, private
  owner questions, one delivery choice, compact letters, color schemes, the production switch,
  the sole board member and welcome-letter invitations, with every page and button name checked
  against the portal.
- Fixed (wording): 0.86.0's note on codes by phone said committee members could not use them;
  only ARC reviewers (with board members, officers, the manager, the auditor and the sysadmins)
  cannot. Other committee members can.

#### 5. Proposed manual checks (`regression/manual.yaml`, MAN-760..762)

```yaml
- key: sole board member acknowledgment on a phone
  check: "With one board member left, they record a co-owner on their own home after a fresh passkey or app check; the banner shows; a second member then seated sees Done alone by the sole board member in My items and acknowledges it with I have read the list on a phone (MAN-760, D177)."
  steps: "Test system with demo data; end all board seats but one; act as that member; seat a second member; sign in as them on a phone."
  last: "not done yet"
- key: held mail review after the production switch
  check: "On the POC after Make this the production site, Open mail to the community lists the held messages by area with recipient and age; Send selected sends only the ticked one, the rest are discarded, and the board gets the summary by count (MAN-761, D178)."
  steps: "POC install with fictional data; as the sysadmin make it the production site; trigger two owner emails; as a board member open mail and send one."
  last: "not done yet"
- key: manuals match the menus and buttons
  check: "Open the owner, board, manager and sysadmin manuals beside the portal in each role: every menu path, page and button named exists with that name (MAN-762)."
  steps: "Demo data; sign in as an owner, a board member, the manager and the sysadmin; follow each manual's Where: lines."
  last: "not done yet"
```

#### 6. Tests run

- New walks: `pytest -n 3 regression/scenarios/test_walks_087.py`: 121 passed.
- Guards: `test_variants_guard.py`, `test_scenario_quality.py`, `test_catalogue_guard.py`,
  `test_access.py`: 260 passed.
- Release readiness (development.md): the whole `regression/scenarios`, split as CI splits it, on a
  database migrated from scratch (`HOA_TEST_DB_TEMPLATE=0`, fresh name `hoa_b087`),
  `-n auto --dist worksteal`: `--shard 0/2` 3127 passed (12 min 44 s), `--shard 1/2` 3127 passed
  (13 min 9 s).
- `core/tests/test_us_english.py`, `test_ux_nav.py`, `test_ci_local_runner.py`,
  `community/tests/test_household_member_wording.py`, `ledger/tests/test_budget_line_category.py`:
  121 passed (after removing one "(formerly "Kind")" the check caught). `test_us_english` passes on
  main's three flagged files (they are excused there), so finding 6 is informational.
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `python3 regression/run.py gate <the four scenario files>`: lint, migrations, secrets and tests as
  CI runs them (2918 passed): gate passed.
- Mutation check on the eight functions: 11 killed, 1 equivalent (recorded).
