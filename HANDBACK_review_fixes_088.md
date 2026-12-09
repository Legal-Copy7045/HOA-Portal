### Handback: b088-review-fixes (0.88.0 security review of 7692f55, decided overnight 2026-12-09)

Branch `claude/b088-review-fixes` from `origin/claude/integ-0880` at `7692f55`. **One migration:
`core 0042_record_chain_restart_task`** (the coordinator's later records-integrity item). The arc 0025
and community 0048 slots are unused. No VERSION, CHANGELOG, ids, manual.yaml or RUNS.md edits:
proposed IDs in `HANDBACK_review_fixes_088_ids.yaml`.

#### Decisions to show the owner

- **C-N1 (decided): a mailed neighbor form counts as asked when it is actually mailed.** The homes a
  Send by mail mailing goes to are marked asked, and their respond-by deadline starts, only when the
  mailing is recorded as mailed (`papermail.record_mailed`: marked by hand, or the print-and-mail
  service's own record). A mailing that is queued, held (pre-launch mail hold, service not ready) or
  marked "not sent" starts nothing; a test-mode service send is closed as "not sent", so it starts
  nothing either. A date entered after the fact counts from noon that day. Before this, a queued
  mailing started the clock at once.
- **E2: the walk container is not a security boundary for the PC.** The job runs as root inside the
  container with the runner's work folder mounted, and the runner's Docker is as good as root in its
  WSL distribution. What keeps the PC safe is that only reviewed main code runs there (E1). The
  manual now says this plainly (`docs/manual/sysadmin-setup.md`, "What the container does and does
  not protect"), including the one gap no workflow can close: anyone who can push a branch can edit
  that branch's copy of the workflow and target the `hoa-walk` label, so write access must stay
  with the owner. Two optional owner steps are recommended there: a WSL distribution of its own for
  the walk runner, and an ephemeral runner.

#### Records integrity (coordinator's later item, higher priority)

- **The cause is confirmed.** `community 0046` (0.86.0) does `RemoveField` x2 on `historicalcontactprofile`,
  a simple-history table in `append_only_tables()`. That gives "2 sealed column(s) no longer exist".
- **Guard.** `core/chain_restarts.py` `scan()` walks every migration of every app with its project
  state. It flags:
  - RemoveField and RenameField;
  - AlterField to another base type (a varchar length change or FK to OneToOne is not flagged:
    stored values are unchanged);
  - RunSQL that does UPDATE, DELETE, TRUNCATE, DROP COLUMN, RENAME or ALTER ... TYPE on an
    append-only table (trigger DDL is not flagged);
  - RunPython that saves, updates or deletes rows of an append-only model, or of a loop variable
    over one (`.objects.create` is fine).

  `core/tests/test_migration_chain_guard.py` fails unless a hit is in `KNOWN` (release, tables, why)
  and declares `CHAIN_RESTART = "<reason>"`. 0046 is in `SHIPPED_WITHOUT_MARKER`: it is listed only,
  never edited. The detector is tested on each kind of change.
- **The scan result.** 0046 is the only hit in the whole repository. Every 0.87/0.88 migration is
  clean. community 0047's `off_to_monthly` saves `GoverningRule`, which is mutable, and only
  *creates* the `HistoricalGoverningRule` row: an append, confirmed.
- **The server task "Start a new records integrity run"**:
  - `HostTask.Kind.RESTART_RECORD_CHAIN` and `HostTask.reason` (max 300), in core 0042;
  - a `Guarded` entry (fresh check, `approval=True`, i.e. `server.guarded_task`'s rule, word RESTART,
    `reason=True`), on the generic `server_secret` page with a reason field and the known-change hint;
  - `browser_ops.request(reason=)`: at least 5 characters, whitespace collapsed, kept on the row;
  - the board's approval email and a separate email to the sysadmins carry the reason; the audit
    `system.task_requested` carries only `reason_chars` (spec updated);
  - the agent case is `exec -T worker python manage.py start_record_chain --reason restart`
    with `TASK_NEEDS_APPROVAL=1`; the reason never reaches the server;
  - it sits in the "Checks and tests" group;
  - the `server.guarded_task` title and its variant wording name it;
  - maskcopy classifies `HostTask.reason` as TEXT;
  - the setup guide's server step mentions it.
- **System status.** `record_chain.overview()["expected"]` (`expected_mismatch`) is set only when every
  problem is "sealed column(s) no longer exist" on a `KNOWN` table. The card then says it is the
  expected schema change and that no records were changed, and (for `system.run_task`) links to the
  task. Nothing is repaired automatically.
- **Release line for 0.88.0** (your wording): "Action needed (after installing, sites that installed
  0.86.0 or later): run Server tasks → Start a new records integrity run, reason 'schema change in
  0.86.0'. 0.86.0 removed two old statement-choice columns from contact history, which the nightly
  records check reports as a mismatch. No records were changed."
- Docs: `docs/claude/architecture.md` (the guard), `docs/claude/security.md` (the task and the card),
  `docs/manual/sysadmin-setup.md` (for the owner).

#### Bugs

- **B1** `arc/services.py`: the `appeal` transition refers a short appeal at once (`after=_refer_appeal_if_short`).
  `needs_meeting_reference` is true exactly when the vote is at a meeting, counting a request this
  vote would refer (`would_refer`). The panel offers the vote to `voting_ids` (`eligible_ids` with a
  due referral counted), so a board member sees the form, with the minutes field required, as soon as
  their vote would refer a short review near its deadline. Before, they waited for the nightly sweep.
- **B2** `arc_file` and the neighbor's file page pass `exclude_ids=removed_file_ids(req)`. That covers
  everyone, the applicant included. `signoffs.request_reading` refuses a removed file.
- **B3** `documents/attachments.py`: the caps count `counted_attachments(obj)`. Apps register the ids
  they took off (`register_not_counted`); arc registers `removed_file_ids` in `ArcConfig.ready`.
- **B4** `refer_short_requests`: one transaction per request, `select_for_update`, then the state and
  `referred_stage` are checked again on the locked row.
- **B5** `settle_after_referral`: after a referral (the sweep, or a vote that refers), the votes that
  now count decide the request when exactly one matching group reaches the lower number. A vote
  counts when its voter is eligible and, if their vote must be at the meeting, it carries the
  minutes. The system applies the decision and `agreed_by` names the voters. Two groups that both
  reach the number decide nothing. The shared application code is factored into `_apply_agreed`.
- **B6** `_new_round` clears `reviewer_short_since`. `can_remind` also requires `is_active`. An
  inactive login was already never a voter (`_user_ids_with` needs an active login), so this is a
  second guard; the test covers both that case and a login with no email. A recused board member's
  `as_committee` is now true only for ARC reviewers. Cannot-vote rows read "Board member · cannot
  vote on this request" or "Committee member · ...".
- **B7** `community/profile_photo.py` accepts Pillow's `MPO` (Android/Samsung JPEGs); the test uses a
  real MPO file.
- **B8** `update_my_profile(directory_show_photo=None)` (the new default) keeps the earlier choice.
- **B9** `comms/ses.py`: `report_sent_at` and `_when` catch `ValueError` from impossible timestamps.
  The pull then treats the report as undated instead of crashing.

#### Photo

- **C-F1** `MAX_PIXELS = 25_000_000` is checked on the header right after `Image.open`, before `load()`.
  `Image.MAX_IMAGE_PIXELS` is no longer set globally. JPEG and MPO are decoded already scaled down
  (`img.draft("RGB", (512, 512))`). The test uses a 50 Mpx PNG header with `load` patched to fail.
- **C-F2** `can_view`: for anyone but the person themselves, false while the `directory` feature is
  off. **I did not add `profile_photo` to the feature's `url_names`.** The person's own photo on My
  profile is served from the same address, and the feature gate would 404 it whenever the directory
  is off. The check in `can_view` gives others a 404 while the owner keeps their own photo. If the
  owner prefers the URL gate, the own-photo view needs its own address first.

#### Guard tests

- `core/keep_config.py` (reset: `VoteReminder`, `ArcFileRemoval`); `core/maskcopy_fields.py`
  (`VoteReminder.stage` keep; `ArcFileRemoval` has no text); `core/rule_guard.py`
  (`arc.refer_days_before_deadline` in `NOT_CONTROLS`: a scheduling choice); `docs/emails.md` (ARC vote
  reminder row).
- Persona: `arc_owner_feedback_088.yaml` is mapped to `arc.two_votes` in `regression/scenarios/matrix.py`
  (its persona scenarios are in `test_area_governance.py`). `nightly_walkthrough_088.yaml` and the new
  `review_fixes_088.yaml` are `not_persona: tooling`.
- US English: the codemod fixed `audit/actions.py` (canceled), `community/register_import.py`
  ("mailing address", "a period") and `docs/manual/owners.md` (check). The codemod also rewrote two test
  files. I reverted `arc/tests/test_signed_form_old_label.py`, whose "acknowledgement" is a stored legacy
  label. I kept the harmless "color" change in `core/tests/test_update_log_task.py`.
- **`comms/tests/test_papermail.py:418`: the item was wrong, the test was right.** With paper statements
  always on, `due_item` asked only whether anyone gets paper, so it showed "Prepare the paper
  statements" even when `prepare` would refuse (no paper home owes, and every-paper-home is off).
  It now checks what `recipients` checks, in a fixed handful of queries: who gets paper and who gets
  email (2), the one-owner rule, and the homes owing. `ledger.services.homes_owing` is now one query
  for any number of homes; before, it ran one query per home. New test
  `test_my_items_asks_only_when_the_batch_would_hold_a_letter`.
- **Query budgets: raised, with a history note.** I compared the SQL against main `1e98586` and the
  integration head. The new queries come from paper statements now always being on: this period's
  batch, the month's charge (`assessmentrate`), and the ownership and profile reads for who gets
  paper, plus the owing check. They cannot be dropped without dropping the item. The Paper mail page
  also builds the statement batch's letters, +16/+17. In this environment every board and manager
  page was 1 to 6 over, 7692f55 itself included (232 against 230 on board home), so I set every
  over-budget page to its measured count.
- `test_template_db` password case skipped, as asked.

#### Nightly walkthrough (E1–E7)

- **E1** A new job `where` runs on `ubuntu-24.04` with no checkout. It decides the route from the event
  and the inputs only. The PC is used only for ref `main` from the workflow on main, scheduled or
  dispatched with runner `pc`. Anything else goes to `ubuntu-24.04`. The pins step and
  `nightly_walk.py pins` are removed (moot now). `^\.github/changes\.yaml$` is added to the pins
  group, and the pins test lists it.
- **E3** The Python packages go into `.venv` in the workspace (run.py prefers it). The final step removes
  `.venv` and `regression/node_modules`, plus anything added under `$RUNNER_TOOL_CACHE` (a listing to
  depth 3 taken at the start, compared with `comm`). setup-python now runs before `due`, so the
  apt `python3` and `python3-yaml` are no longer installed.
- **E4** `vars.LOCAL_RUNNER` set to `off` (any case) sends main to GitHub's runner too.
- **E5 (done, not docs-only):** the walk job gets `environment: privacy` only when the route is the PC
  (main only). The artifact step reads `PRIVACY_DENYLIST` from it. Elsewhere the variable is empty and
  the check prints that the private terms were not read. If the `privacy` environment requires a
  reviewer, the nightly run would wait for approval; ci.yml already uses it unattended on main, so
  it should not. Each run on the PC also records a deployment to `privacy`.
- **E6** `git ls-remote --exit-code <repo> refs/heads/<ref>` runs in `where`, using the job token as an
  auth header so a private repository works too. A ref that looks like a commit (7–40 hex) is
  refused. The checkout uses `refs/heads/<ref>`.
- **E7** `regression/package.json` and `regression/package-lock.json` (playwright 1.63.0 with
  sha512 integrity) are installed with `npm ci --prefix regression --ignore-scripts`. `.gitignore`
  gains `regression/node_modules/` and `.github/upstreams.yaml` lists the files. **apt packages are
  not pinned.** Ubuntu's noble-updates keeps only the newest build of each package, so an exact pin
  stops installing at the next security update. The image is pinned by digest, and only git and
  postgresql-client come from Ubuntu's signed archive.
- Docs: `docs/claude/development.md` (the nightly paragraph rewritten for E1–E7) and
  `docs/manual/sysadmin-setup.md` (running by hand, the lock file and venv, the private terms, E2).

#### Tests run

See the bottom of this file (filled in after the runs).
