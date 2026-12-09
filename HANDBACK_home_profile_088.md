# Handback: 0.88.0 My home, My profile and My account (claude/b088-home-profile)

Owner feedback from testing (2026-12-08), items 1 to 8, plus the coordinator's
follow-ups (the owner's My profile mockup, second version, and the profile photo).
Base: `origin/claude/integ-0870`. No VERSION, CHANGELOG, `regression/ids/*`,
`regression/manual.yaml` or RUNS.md edits: proposed IDs are in
`HANDBACK_home_profile_088_ids.yaml`.

Migration: `community.0047_transfer_request` (one file: the `transfer` action and
`settlement_date`; the profile photo fields on `ContactProfile` and its history;
a data step turning a stored `statements.paper_frequency` "off" into "monthly").
No ledger migration. Nothing changes in the ledger.

## What was built, item by item

1. **Change my name** left My home and is on My profile (About me). Each owner on the
   deed asks only for their own name (`name_changes.request_own_name_change`;
   `request_account_change` now refuses anyone else's: "You can ask to change only
   your own name"). **Behavior change:** one's own name used to change at once; it is
   now a request a board member other than the person approves (the coordinator's
   "the board still approves"). Co-owner renames are gone. 0.86.0's "Are you trying
   to change ownership?" prompt stays, now with three answers: **Yes, the home is
   being sold** (opens Request a transfer, buyer filled in), **Yes, an owner joins or
   leaves the deed** (opens the deed change, Add an owner filled in), **No, it's my
   name** (sent, flagged for the board). Household members and contacts are pointed
   to the board (`request_own_name_change` needs an owner on the deed). The old page
   `owner_name_change` (by ownership id) is removed; the new one is `my_name_change`
   (no id). Ask to add someone is above the deed change.
2. **Household members**: one list of everyone on the account, each with a role badge
   (Owner on the deed + how they hold it; Household member; View-only contact; Tenant).
3. **Request a transfer to a new owner** beside **Ask to change the owners on the
   deed** (which now says it is for corrections and adding or removing a co-owner,
   not a sale). The request (action `transfer`: expected closing date, buyers if
   known, a note; one waiting per home) goes to the board; ticked, it also asks for
   the resale certificate as the owner (`ledger.services.request_resale`, offered only
   with `resale.request` and no open certificate). It has **no Approve**: the board's
   card shows **Start the transfer** (`lot_transfer_sale?from_request=<id>`, closing
   date prefilled; hidden on one's own home), and recording the sale with Transfer to
   new owner closes it as approved by the recording board member
   (`community.services.close_transfer_requests`, audit `account.change_decided`
   `how=transfer_recorded`). Decline and withdraw work as for any request. The D167
   transfer rules are unchanged; nobody acts in another's name.
4. **Install the app** removed from My profile (the PWA manifest stays; browsers can
   still install).
5. **My profile redesign** built to the owner's mockup (second version): a header with
   the photo or initials circle, name, role and home; six cards two by two (one column
   under 820 px): About me (Change my name), How we reach you (the one delivery choice,
   a summary of what is on file, **Edit contact details** folding the full email,
   phone with text alerts, and mailing address forms; opens itself for a bounce or an
   address to check), Owner directory (owners only: listed, also email, phone, photo;
   Save listing), Email updates (summary, **Change email updates** folds the choices,
   push on this device), Sign-in and security (On/Off chips, Manage sign-in), Words and
   data (finance words, Download my data); then Appearance across with the mode as a
   segmented control and the seven schemes plus Site default as round swatches,
   centered on a phone. The mailed-letter "Get our letters by email" block stays at
   the top; tenants get no delivery choice and no directory card. The directory and
   email-update cards save separately (`update_my_profile(in_directory=None)` leaves
   the listing as it is).
   **Profile photo** (new): set, replace or remove one's own (JPEG/PNG up to 5 MB,
   type-checked, scanned before decoding, re-encoded as a square 512 px JPEG without
   EXIF or GPS, private storage, old file deleted after commit); served only to the
   person, or to `directory.view` holders while the person is a current owner listed
   with **Also show my photo** (off by default for everyone, new people included);
   anyone else 404; never in emails or the export (only `has_photo`); maskcopy CLEAR;
   audit `profile.photo_set` / `profile.photo_removed` (person id only). Photo views
   are not audited (one event per face on the directory page); say if you want them.
6. **Without email consent, everything by mail** (reverses 0.86.0): `statement_by_email`
   is a login with the email choice; mail or never answered means the paper statement
   for owners on the deed, whatever the setting; the statement email goes only to those
   who chose email (household members and contacts too; they never get paper). Removed:
   `paper_statements_on`, My profile's "we keep emailing" line, the statement email's
   "You chose mail" footer. **The paper-statements setting:** paper statements are now
   always on; `statements.paper_frequency` keeps only monthly (default) or quarterly;
   "off" is gone (a stored "off" became "monthly" with a note and a history row). The
   D178 release re-check skips a statement for anyone without "email". D44 unchanged.
   **Trade-off:** a household member or contact who never answered stops getting the
   statement email until they choose email.
7. **Upcoming charges (next 90 days)**: every charge due in the next 90 days
   (`ledger.services.upcoming_within`: dues, special assessment and payment plan
   installments; the credit drawn down as before).
8. **Special assessment card**: share, then "N of M payments made · due monthly on the
   7th · next $X on <date>" (`special_assessments.progress` / `cadence`), the schedule
   behind **Show the schedule**.

## Tests and suites

- New: `community/tests/test_transfer_request.py`, `community/tests/test_profile_photo.py`,
  `ledger/tests/test_home_profile_088.py`; reworked `community/tests/test_owner_name_change.py`,
  `community/tests/test_delivery_choice.py`, `ledger/tests/test_statement_email.py`;
  updated `core/tests/test_url_matrix.py` (`my_name_change`, `my_photo`, `profile_photo`),
  `core/tests/test_long_pages_068.py`, `core/tests/test_walkthrough_068_words.py`,
  `comms/tests/test_pwa_push.py`. Cross-owner, ownership transfer, recusal (own home,
  own name) and audit covered.
- Persona suite: `regression/scenarios/test_home_profile_088.py`, five functions
  (`names.own_only`, `account_change.transfer_request`, `profile.cards`,
  `statements.no_consent_by_mail`, `my_account.upcoming_and_special`) with decisions;
  `statements.monthly_paper`'s variant is now monthly/quarterly.
- Catalogue: `regression/catalogue/home_profile_088.yaml` (new); `delivery_choice_086.yaml`
  entries updated for the reversal.
- Docs: `docs/manual/owners.md`, `board.md`, `finance.md`; `docs/claude/authorization.md`,
  `comms.md`, `ui-navigation.md`; `docs/decisions.md` addenda to D183 and to D41/D167.

## Results (on the final head, base `origin/claude/integ-0870` b08ee31 merged in)

- **Gate** (`regression/run.py gate`, own test paths, tests as `nobody` as CI runs them):
  lint clean, migrations no changes, secrets (gitleaks) none, **2866 passed**.
- **Persona suite as CI**, each worker migrated from zero (`HOA_TEST_DB_TEMPLATE=0`, fresh
  database names), `--shard K/2 -n auto --dist worksteal`: shard 0 **3177 passed**, shard 1
  **3176 passed**. Shuffled once (`SCENARIO_SHUFFLE=2026`, `-n 4`): **6353 passed**.
- Changed areas' unit tests (profile, delivery, statements, paper statements, URL matrix,
  maskcopy, audit, checklist and neighbours): all pass (2448 + 162 on reruns after fixes).
- Found and fixed on the way: the Getting started "Email updates" step closed itself for anyone
  not on email (now only an explicit mail choice skips it); a scenario leak of my own (it
  refreshed the shared persona Person, so a renamed name outlived the rollback).
- Not run: the whole unit suite at once, and the mutation check for the five new functions.
- Merge note: `regression/scenarios/matrix.py` conflicted with the integration branch's B087
  walks (both appended functions and decisions at the same place); kept both, 208 functions,
  each with a decision.

## For the integrator

- Retired test IDs and renamed tests are listed in the IDs file.
- Manual checks MAN-800..MAN-807 proposed (names match the catalogue).
- The mutation check was not run for the five new functions.
