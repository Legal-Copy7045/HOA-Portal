# Handback: b083 register emails (branch `claude/b083-register-emails`)

Owner decisions 2026-12-07: a re-upload of the register fills in missing emails (conflicts listed, changing nothing), and an "Email on record" box on the person's page. VERSION, CHANGELOG.md, CLAUDE.md, regression/ids/*, regression/manual.yaml and RUNS.md are untouched; community/setup.py and the comms transport are untouched.

## Files

- `community/register_import.py`: `Check.emails` / `conflicts` / `own_emails`, counts `emails`, `email_conflicts`, `emails_left`; fingerprint includes the email count; `_email_fills` (name match, the five conditions, conflicts a-d plus "given to two owners"), `_email_holders` (a few queries for the whole file); `write` fills emails first (so a same-name owner of a new home in the file is matched to them), audits `register.emails_filled` `{"emails": n}`, stores `counts["conflicts"]` (lot numbers and fixed wording only); `refuse_own_stages` also audits own-home email refusals; `run_import`'s `register.imported` gains `emails`, `email_conflicts`; INSTRUCTION_NOTES updated (template's Instructions sheet).
- `community/services.py`: `name_key` (the existing Add a person rule, moved out of `similar_people`), `email_in_use`, `clean_email`, `set_email_by_board`, `fill_email_from_register` (re-checks everything under the row lock), `SIGNED_UP_EMAIL`.
- `accounts/services.py`: `revoke_for_new_address` (open emailed invitations revoked, token hash cleared, `invite.revoked` with `reason: email_changed`), `email_on_a_login` (User and allauth addresses).
- `audit/actions.py`: `register.emails_filled`, `person.email_set_by_board`; `register.imported` + `emails`, `email_conflicts`; `invite.revoked` + `reason`.
- `community/views.py` (`person_email`, `_email_card`), `community/forms.py` (`PersonEmailForm`), `community/urls.py` (`board/people/<pk>/email/`), `community/register_views.py` (statuses, `nothing_to_do` counts emails, success message).
- Templates: `community/person_detail.html` (Email on record card `#email`; Login card links to it), `community/register_import_check.html` (headline lines, conflicts box, button text), `community/register_import_done.html` (emails added, conflicts), `community/register_import.html` (upload page sentence), `accounts/rollout/page.html` ("No email on record: add it" links to `person_detail#email`).
- Tests: `community/tests/test_register_emails.py` (new), `core/tests/test_url_matrix.py` (`person_email` as POST, person).
- Docs: `docs/decisions.md` (D54 addendum), `docs/claude/operations.md` (register import line), `docs/claude/authorization.md` (Email on record), `docs/manual/board.md` (People; Invitations), `docs/manual/sysadmin-setup.md` 6.1 step 6, `regression/catalogue/register_import.yaml` (new entry).

## Second round (coordinator, owner 2026-12-07): conflicts with a choice, and the export

- Files: `community/register_import.py` (`Conflict`, `_compare` replaces the email-only pass, `_profiles`, `_type_allowed`, `chosen`, `needs_fresh`, `_apply`, `export_rows` / `export_csv` / `export_xlsx` on the template's builders, `_unquote`), `community/register_views.py` (`register_export`; the run view posts `choice-*` and asks a fresh check first for contact-detail choices), `community/services.py` (`set_lot_address` new; `add_contact_method(untyped=)`; `MAILING_VIAS` adds `register_import`), `community/urls.py` (`lots/import/current.<csv|xlsx>`), `community/management/commands/import_register.py` (prints conflicts, keeps the portal's), templates (check page conflicts table with radios, done page kept/changed list, import page download link), `audit/actions.py` (`register.changes_applied`, `register.exported`, `lot.address_changed`; `register.imported` now `emails`, `conflicts`, `changed`), `core/tests/test_url_matrix.py` (`register_export`), tests `community/tests/test_register_export.py` (new), docs (D54 second addendum, operations.md, board.md, sysadmin-setup 6.1), catalogue entry.
- **Export strictness**: the strictest existing board export of people's details is the roster's CSV (Homes and owners, roster view: emails, phones; board, formula-safe, audited, no fresh check). The register export follows it: board only (`ownership.manage`), no fresh check, every cell formula-safe (`core.lists.safe_cell`; the reader undoes our own quote so `+44...` round-trips), `private, no-store`, made in memory and never stored, audited `register.exported` with rows and kind only.
- **What the export holds**: every current ownership, one row per owner (joint owners repeated), the legal name when recorded else the display name, email, the ownership's start date and type, the first phone as shown ("(215) 555-0100"), the mailing address for post (street and unit joined), collection columns empty. Former owners and homes with no current owner are left out (a register row needs an owner; such a home would be a problem on re-upload).
- **What counts as a conflict**: the home's address (any home already on record); owners differing; for matched owners, a different email, a phone in the file not on their phone list, a different mailing address, a different ownership type. A blank phone or mailing cell says nothing (no conflict, nothing removed). The email fill-in for someone with none stays automatic, as approved earlier.
- **"Use the file's"** goes through each field's own service inside the import's transaction (any refusal rolls the whole import back with a message naming the lot and field): `set_lot_address` (new: there was no service for a home's address; board `ownership.manage`, never one's own home, `lot.address_changed` with the lot id, simple_history keeps the old one), `set_email_by_board`, `add_contact_method` (the phone is added to their phones; untyped since the register has no Cell/Home/Work column, rather than inventing one), `record_mailing_address` (`via=register_import`, the person told), `set_ownership_type`. The ownership type is offered only where the deed rules allow a board correction (sole for one current owner, joint for two or more, trust or entity); otherwise the conflict says it needs an owner request with the deed, or a transfer.
- **Fresh check**: email, phone and mailing choices ask for it in the view before anything is written (`fresh_mfa.ask` keeps the posted choices and finishes after the check); the services check again. Address and ownership type need none (their services ask none).
- **Never applied**: owners (no radio; a link "Record the sale as a transfer on the home's page"; `_apply` refuses even if called), a signed-up owner's email, an email someone else has or the file gives to two owners, and anything on the importer's own home ("Your home: another board member decides").
- **Fingerprint** now includes the conflict and choice counts, so the figures confirmed are the ones written.

## Choices made

- **The "duplicate-file refusal"**: there is no hash-based refusal in the code; the refusal is per upload ("This file has already been imported", row lock). Kept as is. A byte-identical file uploaded again is a new upload whose check shows "Nothing to change" (nothing to fill); an edited file with emails added shows "N emails to add" and imports, whatever earlier files were imported.
- **Name matching**: `services.name_key` (case, spacing, punctuation, a "(demo)" mark; the existing Add a person rule), against the display name or the legal name (the file holds the deed name).
- **Conflict (a)**: the home's set of owner names in the file and on record must match both ways (a co-owner on record missing from the file is a conflict too); then nothing on that home is filled. Reported whether or not the file gives emails for that home, since it is the unrecorded-sale signal the owner asked for.
- **Extra conflict**: "the file gives the same email to two different owners" (the owner's fifth condition). The same owner (same name, same email) on two homes is filled once.
- **(d) "someone else"**: another person's `Person.email`, another person's email `ContactMethod`, a login's address (User or allauth). The person's own contact method with that address is not "someone else".
- **Own matter (import)**: as the import treats one's own home (it lists the importer by email, or `conflicts.own_matter` on the lot): its emails are left for another board member, noted on the check page ("is your home: its emails are left for another board member"), counted (`emails_left`) and audited `policy.own_matter_refused` (area `register`, action `fill_email`) before the import's transaction, like `own_stages`. Another board member's upload of the same file fills them.
- **Own matter (person page)**: one's own record ("Change your own email on My profile.") and a household member's (`conflicts.shares_a_home`, the D65 household rule used for login suspension) are refused and audited (area `person`, action `email_set`); the card shows why instead of the form.
- **Invitations**: they store their target in `Invitation.email` (normalised) and only the token's hash; `matches_record` already refused a link once the record's email changed, but only at acceptance. Now setting or changing the email revokes every open emailed invitation of the person in the same transaction (revoked_at, revoked_by, token hash cleared), so the old link is dead at once. A printed letter (paper channel) is left open: it went to the postal address, not an email, and its sign-up confirms an address of the owner's own.
- **Fresh check (revised at the coordinator's direction, 2026-12-07)**: the Email on record box follows the 0.59.0 staff contact-change rule, as the mailing address does: `set_email_by_board` calls `_refuse_staff_change_without_fresh` (refused and audited `contact.staff_change_refused` without a fresh passkey or app check; the page redirects to the check and back). The signed-up refusal is checked first so it is never hidden behind the check. The fresh registry's line for that function now names it (`core/fresh_mfa.py`). The register re-import fill-in keeps the import's own rules (no fresh check, as the import has none).
- **Audit**: `register.emails_filled` carries only the count (the existing `register.imported` carries counts only); the person's change history (simple_history) keeps each before and after. `person.email_set_by_board`: person id, replaced, invitations cancelled.
- The `import_register` command fills in too (same `write`), audited the same way.
- Email addresses are stored lower case (as `normalize_email_address` does for invitations and logins).

## Tests

- `python3 regression/run.py --stage ci`: 14 pass, 0 fail (bandit, ruff, migrations check, audit, versions, privacy).
- `pytest community/tests/ accounts/tests/ core/tests/test_url_matrix.py core/tests/test_query_budget.py audit/`: 3,942 passed.
- Changed existing tests: `community/tests/test_register_import.py::test_lots_with_current_owners_are_left_alone` (its file names a different owner than the one on record, so the home now shows "a conflict to look at"; still left alone) and `::test_audit_metadata_is_counts_only` (`register.imported` gains `emails`, `email_conflicts`).
- URL matrix: `person_email` classified (POST, person), so the cross-owner and role sweeps cover it.

New test node ids (36):

- `community/tests/test_register_emails.py::test_a_reupload_fills_in_a_missing_email`
- `community/tests/test_register_emails.py::test_names_match_ignoring_case_spacing_and_the_legal_name`
- `community/tests/test_register_emails.py::test_the_first_upload_without_emails_then_an_edited_file_with_them`
- `community/tests/test_register_emails.py::test_a_home_sold_since_is_a_conflict_and_changes_nothing`
- `community/tests/test_register_emails.py::test_owners_on_the_deed_that_differ_from_the_file_are_a_conflict`
- `community/tests/test_register_emails.py::test_a_different_email_already_on_record_is_kept`
- `community/tests/test_register_emails.py::test_an_owner_who_has_signed_up_keeps_their_email`
- `community/tests/test_register_emails.py::test_an_email_someone_else_has_is_not_added[person]`
- `community/tests/test_register_emails.py::test_an_email_someone_else_has_is_not_added[contact_method]`
- `community/tests/test_register_emails.py::test_an_email_someone_else_has_is_not_added[login]`
- `community/tests/test_register_emails.py::test_an_email_the_file_gives_to_two_people_is_not_added`
- `community/tests/test_register_emails.py::test_the_same_owner_on_two_homes_gets_their_email_once`
- `community/tests/test_register_emails.py::test_the_importers_own_home_is_left_for_another_board_member`
- `community/tests/test_register_emails.py::test_the_command_fills_in_emails_too`
- `community/tests/test_register_emails.py::test_a_change_between_check_and_import_is_checked_again`
- `community/tests/test_register_emails.py::test_the_fill_in_rechecks_under_the_lock`
- `community/tests/test_register_emails.py::test_template_notes_say_what_a_reupload_does`
- `community/tests/test_register_emails.py::test_the_board_sets_the_email_of_someone_not_signed_up`
- `community/tests/test_register_emails.py::test_without_a_fresh_check_the_board_is_asked_first`
- `community/tests/test_register_emails.py::test_an_invalid_email_is_refused`
- `community/tests/test_register_emails.py::test_an_email_someone_else_has_is_refused[person]`
- `community/tests/test_register_emails.py::test_an_email_someone_else_has_is_refused[contact_method]`
- `community/tests/test_register_emails.py::test_an_email_someone_else_has_is_refused[login]`
- `community/tests/test_register_emails.py::test_their_own_contact_method_is_not_someone_else`
- `community/tests/test_register_emails.py::test_once_signed_up_the_email_is_theirs`
- `community/tests/test_register_emails.py::test_a_board_member_cannot_set_their_own_email`
- `community/tests/test_register_emails.py::test_a_household_member_is_left_for_another_board_member`
- `community/tests/test_register_emails.py::test_only_the_board_sets_an_email[manager]`
- `community/tests/test_register_emails.py::test_only_the_board_sets_an_email[owner]`
- `community/tests/test_register_emails.py::test_only_the_board_sets_an_email[sysadmin]`
- `community/tests/test_register_emails.py::test_only_the_board_sets_an_email[arc]`
- `community/tests/test_register_emails.py::test_an_owner_cannot_set_a_co_owners_email`
- `community/tests/test_register_emails.py::test_a_new_email_cancels_the_invitation_sent_to_the_old_one`
- `community/tests/test_register_emails.py::test_the_same_email_again_changes_nothing`
- `community/tests/test_register_emails.py::test_the_ownership_transfer_and_the_email_box`
- `community/tests/test_register_emails.py::test_invitations_page_links_no_email_rows_to_the_persons_page`

## Manual check 2 (id suggestion "download the current register, edit it and upload it again")

On the POC as a board member, Import homes and owners → Download the current register (.xlsx). Open it in Excel: the Register and Instructions sheets, one row per owner, no formulas, phones and ZIP codes intact. Upload it unedited: "Nothing to change". Then edit one home's address, one not-signed-up owner's email, a phone, a mailing address, a joint owner's type to trust and one home's owner name; upload. Check the conflicts table shows both values side by side, each starting at "Keep the portal's (recommended: it is the up-to-date record)", the owner-name row has only the transfer link, and a signed-up owner's email has no choice. Choose "Use the file's" for the email and the address, Import: you are asked for your passkey or app, then it finishes; the done page lists what was changed and what was kept; the person's page shows the new email; the owner whose mailing address changed gets the usual notice. On a phone, check the conflicts table stacks and the choices are easy to tap.

## Manual check (for regression/manual.yaml, id suggestion "fill in missing emails by uploading the register again")

On the POC as a board member: Homes and owners → Import homes and owners. Upload a register (fictional) for homes that already have owners, without emails; then add emails to two owners in your copy, change one home's owner name (as if sold) and upload again. Check: the headline reads "2 emails to add" and "1 conflict to look at"; the conflict names only the lot ("the owners in the file differ ... record the sale as a transfer on the home's page"); the table shows "Already has owners: 1 email to add" and "a conflict to look at"; Import adds the two emails and the done page lists the conflict again. Then open Invitations: the "No email on record: add it" badge opens the person's Email on record box; save an email (it asks for your passkey or app first), send the invitation, change the email again and confirm the first link says it is no longer valid. Sign up as that owner and confirm their page now shows the email read-only with "This owner has signed up; their email is theirs to change." On a phone, check the Email on record card and the conflicts box fit without sideways scrolling.
