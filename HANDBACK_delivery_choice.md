# Handback: one delivery choice (0.86.0, branch `claude/b086-delivery-choice`)

Decision: **D179** (docs/decisions.md). Migration: `community/0046_one_delivery_choice`
(depends on `community.0045`). No comms migration was needed, so the comms 0050 slot is unused.

## What was built

1. **One delivery choice per person** (owner 2026-12-08: "One setting for communications, if
   they select email, they get email for everything").
   - Kept where the notices choice always was: `ContactProfile.electronic_notice_consent` with
     `consent_changed_at` and the wording version (D44's consent rules unchanged). New reader
     `community.services.delivery_choice(profile)` gives `"email"`, `"post"` or `""` (never
     answered). The wording now names statements and letters, so `CONSENT_VERSION` is
     `2026-12-08` (labels: "Yes, email me notices, statements and letters" / "No, mail them to
     me on paper").
   - Statements follow it: `statement_by_email` = an active login and not `"post"`;
     `statement_by_post` is its opposite for owners on the deed. One channel per person, never
     both. `ContactProfile.statement_emails` and `statement_paper` are removed.
   - Never answered: notices by mail (D44), the statement email still reaches a login (D42's
     default), no login means paper.
   - Household members and view-only contacts get the choice too (same wording); for them it
     decides only the statement email ("mail" = none; they never get paper). Tenants are not
     offered it.
   - Updated: `ledger/statement_email.recipients`, `comms/paper_statements._one_owner` (the D174
     "asked for paper as well" exception is gone; nothing left for it to apply to), the D178
     release re-check (`comms/mailhold_release._email_problem`), the Getting started statements
     step (`community/checklist.py`), `core/keep_config.CONTACT_PREFERENCES` (old keys in saved
     files are ignored), "Download my data" (adds `delivery_choice` and `same_as_home_lot_id`).
   - My profile: one "Notices, statements and letters" section; the two statement boxes are
     gone from Directory and emails (a line points to the choice). The sign-up step, the
     short-link card and the "done" page use the new words.
   - Board's person page: "Notices, statements and letters: by email / by mail (chosen …)",
     with "only they can change it" (`data-testid="person-delivery"`). No board edit path.
   - Register: new last column `delivery` (email, post or blank) on the template, the
     instructions and the download. An upload never changes anyone's choice: a different value
     is a non-choosable conflict ("Delivery choice"); a value for a new owner is a note; an
     unknown word is a problem; a value on a row without an owner is a problem.
   - Setup guide (Statements and notices) and owner help ("How paying works", collections,
     selling) reworded. No new setting, so the wizard guard has nothing new.
2. **"Same as my home's address" for every current home** (`community/profile_views.py`): one
   option per current home (owner on the deed or household member, never a sold home), each with
   its address, when there are several (`home-<lot id>`); one home keeps the single option. The
   pick is kept as `ContactProfile.mail_lot` (new nullable FK) and used by `postal_address` for
   every letter while it is still one of their homes; otherwise each letter goes to its own home
   as before. The board's "home's address" and retention clear it. A household member's single
   home is now their postal address when they choose "Same as my home's address" (it was empty).

## Second round (owner answers 2026-12-08)

3. **Mail choosers keep the statement email while paper statements are off**
   (`community.services.paper_statements_on`, read by `statement_by_email`,
   `ledger.statement_email.recipients`, the D178 release re-check and Getting started). My profile
   says "Until the association mails statements, we'll keep emailing yours." With paper statements
   on, mail choosers get paper only. Tested both ways.
4. **A choice made before owning a home does not carry over**: `record_ownership` (the one place
   ownerships are created: deeds, transfers, approved add-owner requests, register import; a test
   checks it stays the only one) resets the choice of someone who owns no home today to "never
   answered" (`ContactProfile.delivery_reset_at`, audit `profile.delivery_reset`: person id and the
   earlier answer's kind). They are asked once at the next sign-in (the login signal marks the
   session; the dashboard opens the notices step once; "Skip for now" is not forced again), and
   Getting started's step is open again. An owner buying another home keeps their choice.
5. **Rename that looks like another person** (`community/name_changes.looks_like_another_person`:
   the new name is already another person's in the portal, or shares neither the first nor the
   last name, nor a spelling of them, with the current names). On My home's Change name for a
   co-owner it asks "Are you trying to change ownership?" before anything is sent.
   - "Yes, start an ownership change" opens My home's existing "Ask to change the owners on the
     deed" panel for that home, with Add an owner prefilled with the new name and Remove an owner
     with the person replaced. The prefill is carried in the session, never the URL. Nothing is
     sent until the owner sends it with the deed, and the board decides as today.
   - "No, it's the same person with a new name" sends the rename with
     `AccountChangeRequest.name_looks_different`; the board's card shows "Name looks like a
     different person".
   - Audited: `account.rename_prompted` (the choice) and `account.change_requested` with
     `name_looks_different`.
   - Another home's ownership is 404, and a planted prefill for another account opens nothing.
   - New fields `delivery_reset_at` and `name_looks_different` are in the same migration 0046.

## Data migration rule (each person's single choice)

Paper wins where the old choices disagreed; nobody is moved from mail to email.

| Before | After |
|---|---|
| "Also mail me a paper statement" ticked (any notices choice) | mail |
| Statement email unticked, notices not by email (answered mail or never answered) | mail (they got paper statements) |
| Notices by email, only the statement email unticked (got no statement at all) | email (as agreed; they get the statement email again) |
| Notices by mail answered, statement email kept | mail (paper statement replaces the email) |
| Not an owner today, statement email unticked | mail (no statement email) |
| Not an owner today, old "mail" answer, statement email kept | answer cleared (never chosen), so the statement email continues |
| Anything else (incl. never answered, nothing changed) | unchanged |

The rule is `decide()` in the migration, tested directly for every combination.

## Tests run (local Postgres 16, own database `hoa_b086dc`)

- `python3 regression/run.py gate community/tests/test_delivery_choice.py`: migrations and
  secrets PASS; tests 1989 passed, 1 failed (`test_claude_md` token
  `ContactProfile.statement_emails`) and 2 lint errors, all fixed after the run (the docs name
  the removed fields; `ruff check .` and `ruff format --check .` clean; `test_claude_md.py` passes).
- New: `community/tests/test_delivery_choice.py`, 26 tests, all pass (rule, My profile, household
  member, tenant refused, cross-owner, board page read-only with owners refused, ownership
  transfer, audit, migration rule, register download/upload, one/two/former-owner/household homes).
- Changed areas, all pass: paper statements, one-owner rule, mail hold and release, owner
  communications, bounces, notice consent, transfer flow, home town line, demo kept config, keep
  config, statement email, statement send, carried stage, neighbor import, owner help,
  retention, register export/homes/import, how we reach you, long pages 068, walkthrough 068
  words, prefer-email box, recovery (about 950 tests).
- Second round: `python3 regression/run.py gate community/tests/test_delivery_choice.py`:
  lint, migrations, secrets and tests all PASS (2007 passed). `community/tests/test_delivery_choice.py`
  has 43 tests, all pass. The broad batch (all of community, comms, ledger and accounts tests
  plus the touched core tests, 6367 tests) gave 2 failures; both were older tests expecting the
  old behavior (a co-owner renamed from "Test Person N" now asks about ownership; a shared
  statement fixture emails one more owner). Both were updated and pass. The touched persona
  scenarios (statements, delivery, catalogue, variants, people setup, 547) pass.
- Persona scenarios (first round), all pass: `test_variants_finance_notices.py`, `test_area_bank_payments.py`,
  `test_variants_notices_more.py` (statement, delivery, notice, variants), catalogue and variants
  guards, ID files, and the prefer-email scenarios in `test_area_comms_inbox.py`. Changed:
  `payments.delivery_variants` (paper_owner still gets the email: paper statements are off in
  the world), `statements.send` group 2 (renamed,
  email vs paper), the prefer-email wording, the `delivery` axis text; the new catalogue file maps
  to `statements.send`.
- Not run: the whole suite (CI does).

## Proposed changelog lines (0.86.0)

- One choice for notices, statements and letters: each person picks email or mail once on My
  profile, and everything the association sends follows it (D179). The separate statement email
  and "Also mail me a paper statement" boxes are gone; existing choices were moved over keeping
  paper wherever someone had chosen paper.
- Household members and contacts choose too: it decides whether they get the statement email.
- The board's person page and the register download show each person's choice; an upload never
  changes it.
- Fix: My profile's "Same as my home's address" now offers each of your homes when you own more
  than one, and post goes to the one you pick.
- Until the association mails statements, choosing mail keeps your statement coming by email.
- Becoming an owner asks your delivery choice again: a choice made as a household member or
  contact does not carry over.
- Change name: a new name that looks like a different person asks "Are you trying to change
  ownership?" and can start the deed-change request for that home; otherwise the board sees the
  request marked "Name looks like a different person".

## Proposed manual checks (MAN-670..MAN-689 block; for `regression/manual.yaml`)

- MAN-670 `one delivery choice`: as a demo owner choose mail on My profile; post the month's
  charge with paper statements on: no statement email, the home is in the paper batch; choose
  email: the next month's statement email arrives and the home is not in the batch; the board's
  person page shows the choice; on a phone the section reads well.
- MAN-672 `rename that looks like another person`: as a demo owner, Change name for a co-owner to
  a completely different name: the question appears; Yes opens the deed-change panel prefilled;
  No sends it and the board's home page shows "Name looks like a different person"; a spelling
  fix goes straight through; on a phone the two buttons fit.
- MAN-673 `delivery choice asked again on becoming an owner`: record a household member as an
  owner of another home; at their next sign-in they land on "How would you like to get notices,
  statements and letters?" once; skipping does not ask again at once.
- MAN-671 `same as my home for two homes`: as a demo owner of two homes open My profile → Mailing
  address: one option per home with its address; pick the second; a paper letter about the first
  home prints the second home's address.
- Update the existing `monthly statement email` check: "unticking stops the next month's email"
  becomes "choosing mail for notices, statements and letters stops the next month's email".

## ID changes (for `regression/ids/*.yaml`; see HANDBACK_delivery_choice_ids.yaml)

Renamed (keep the IDs): UNIT-2506, UNIT-2512, UNIT-8299, SCN-1170, SCN-1171. New: the tests of
`community/tests/test_delivery_choice.py`.

## Open questions

1. The reset also applies to a former owner who buys again (they own no home at that moment),
   so they are asked again; their earlier answer stays in the profile history.
2. "Asked at the next sign-in" opens the step once per sign-in session after a reset; it is not
   a blocking page (D44), and My items keeps the to-do.
3. D179 is the next free number on `main`; renumber at integration if another branch took it.
