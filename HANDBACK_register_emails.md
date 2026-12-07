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

## Third round (coordinator, owner 2026-12-07): homes without owners, joint owners, D175

### Joint owners: forgiving duplicates (`community/register_import.py` `validate`)
- (a) One email shared within a home: the first owner listed gets it; the others are imported without one, with a check-page note naming them ("Lot N: Pat Example and Sam Example share one email; it was given to Pat Example. Sam Example can add their own later"). Board-only screen; notes are never logged, audited or stored on the import record. Across homes an email still identifies one person (the importer matches by email, as before); the fill-in rule still refuses an email the file gives to two different owners.
- (b) Addresses on one home compare with `address_key` (case, spacing, punctuation, USPS suffixes Lane/Ln, Street/St, Road/Rd, Drive/Dr, Court/Ct, Circle/Cir, Avenue/Ave/Av, Place/Pl, Boulevard/Blvd, Terrace/Ter, Trail/Trl; Way unchanged); the first row's spelling is kept. Truly different addresses stay a problem naming both. The same key is used when comparing the file with the portal (no "Lane"/"Ln" conflict).
- (c) The same owner twice on one home (same lot, name and email) is skipped with a note.

### Homes without owners
- A row with a lot (and street address) but every owner column blank (name, email, since, type, phone, mailing) is a home with no owner yet: created if new, otherwise left as it is. If owner_name is given, owner_since is still required. A lot with both an empty row and owner rows is a problem naming the row. A collection stage on an ownerless row is a problem.
- The address may be blank on such a row (still being built): the home is created with no street address (`record_lot(allow_blank=True)`) and `Lot.label` now reads "Lot 41 (no address yet)" (was "Home 41 (no address recorded)"; `legal_label` follows). A later upload fills in the address of a home recorded without one (`Check.addresses`, through `set_lot_address`; the importer's own home is noted and left); a blank in the file never wipes a recorded address and is never a conflict.
- Headline "N homes without owners yet"; the preview says "New home, no owner yet" / "No owner yet: left as it is" / "No owner yet: address added". An empty row for a home that has owners on record is an owners conflict (no choice; the owners are never changed).
- A later upload with owners for an empty home is today's new-owner path (`fill`), not a transfer.
- Export: a home with no owner is one row with the owner columns empty (blank address too while it has none), so it round-trips to "Nothing to change".
- Letters: `comms.papermail.refuse_unaddressed` refuses to preview or record a mailing (and so print or send it) when a letter would have no address (the home has no street address and its owner has no mailing address), naming the home by its label. The setup wizard's Review step already counts homes without an owner or an address (`setup_views._people_status`); kept.
- Instruction sheet: owner_name and owner_since are "Required with an owner"; notes on joint owners, shared emails and homes with no owner yet.

### What happens today to a home with no current owner (item 3; checked, guards added where needed)
- Monthly charges: before this change `post_monthly_assessments` charged every Lot, so an ownerless home got a charge with no account (or onto a future owner's account by `ledger.accounts.pick`). Now not charged (D175).
- Special assessments: shares were split over every Lot and posted to all of them; now an installment is posted only for a home with an owner on its due date (shares unchanged as levied). Late fees: now never for an ownerless home. Interest: already required an open account.
- Statements: `ledger/statement_send.py` already refuses a home with no current owner; the monthly statement email goes per account (none for an ownerless home). No change.
- Invitations: the roll-out lists the home with "No owner recorded" (`{% empty %}`) and filters it out of every batch; no crash. No change.
- Votes and turnout before this change: formal votes and elections counted every Lot (`Lot.objects.count()` snapshot at opening), meeting quorum counted every Lot live, the window fallback too; surveys and informal polls already counted people with a current ownership. Now changed by D175 (owner decision) to homes with an owner.
- Dashboard: the board's figures count homes with a balance; the owner's dashboard works from the owner's own homes. No crash, no change.
- Declarant/builder: the Declaration rules data has no declarant, builder, developer or unsold-lot concept (only the declarant-appointed board seat and ARC appointer). Who pays for unsold lots is the coordinator's question for the owner.

### D175: no dues and no quorum count without an owner; first owner prorated
- One helper, `community/owned_homes.py` (`owned_lot_ids(on)`, `split`, `counted_homes`, `uncounted_homes`), used by every generator and denominator. Decision entry D175 in docs/decisions.md (both rules, the proration addendum and the go-live guard; the board to confirm against the Declaration's assessment article and the quorum articles). Renumbered to D175 at the coordinator's direction (the mail hold is D173, the comms one-owner rule D174). The governance migration `0034_homes_not_counted` clashes in number with the household-member branch's label-only 0034; the coordinator renumbers that one at integration.
- Dues: `post_monthly_assessments` (owner on the month's 1st; audit `without_owner`, `prorated`; the board's message "N homes without owners: no charge"; posted/missed checks count homes with an owner), `special_assessments.post_due` (owner on the due date), both late-fee candidate lists (owner on the fee date). A source test checks each generator reads `owned_homes`. The ledger account model is unchanged: `Account` is opened only by `record_ownership`, so an ownerless home has none.
- The home's page note (board with `ledger.manage`): "Owner since <date>: charges for earlier months were not posted. Add any that are owed by hand." with the prorated first charge it would have been, and a link to Charge back a cost (the existing free-form charge; a second board member approves). It counts months since the deed date when other homes were charged and this one was not.
- First owner prorated (owner: "yes, prorate the first owner, whole months on sales"): `prorated_cents(amount, start)` (days from the start to the month's end inclusive / days in the month, whole cents, half up), "(Prorated: N of M days)", dated the start. A first owner is an ownership starting after the 1st with no owner the day before (`first_owner_start`); a sale or an added co-owner never. Posted by the monthly run, or at once from `record_ownership` (`post_first_month`) when that month was already posted; never an earlier month. Rule `dues.prorate_first_month` (on by default, Dues group, so it is on the Setup guide's "The monthly charge" step without touching community/setup.py), audited `community.rule_changed`, board emailed (`notify_board` kind `prorate_changed`). Monthly dues only.
- **Go-live guard (date used):** proration and the note apply only when the ownership starts on or after `charges_began()`, the first day of the earliest monthly charge period on record. There is no separate charge-start setting (the books' start is an accounting date, not the dues start). With no charge posted yet (setup) nothing is prorated and no note shows. Owners imported with old deed dates after an address-only load are ordinary owners: whole months from the next period, no note (tested both before and after the portal's charges began).
- Quorum and turnout: `open_vote` and `open_voting` fix `eligible_lots` (homes with an owner) and the new `homes_not_counted` when voting opens (migration `governance/0034_homes_not_counted`, the vote freeze trigger now covers it; votes opened before keep their snapshot and show no line); `quorum_status` counts homes with an owner on the meeting's date (the date its attendance and proxies already use); `window._lot_count` (no snapshot) likewise. Turnout card and meeting quorum card: "N homes without owners are not counted".
- Tests needing an owner: 21 existing ledger and phone-layout tests charged homes that had no owner on the months they post (fixtures with bare `LotFactory()` or `make_member(lots=)`, whose owner starts 300 days back). Fixed by giving those homes owners from long ago (`make_member(since=LONG_AGO)`, the new `owned_lot()` factory); no assertion was weakened.

### Final test results (all rounds, latest code)
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- Whole suite (`pytest -n 8`): 14,260 passed, 6 skipped; the 32 failures in that run were 27 comms inbox and template-database tests that failed only because the run reused stale test databases (all pass on fresh databases) and 5 real ones, now fixed: the charge step's key order test and the Pennsylvania guidance registry (the new rule `dues.prorate_first_month`), and three disbursement tests whose fake periods ("2099-t1") broke `charges_began()` (it now reads only YYYY-MM periods). Those 5, the comms/template ones and the D175 files rerun on fresh databases: 256 passed.
- New test files in later rounds (99 test cases; node ids without parameters):
- `community/tests/test_register_export.py::test_a_signed_up_owners_email_is_never_changed`
- `community/tests/test_register_export.py::test_an_email_someone_else_has_has_no_choice`
- `community/tests/test_register_export.py::test_an_ownership_type_the_deed_rules_do_not_allow_has_no_choice`
- `community/tests/test_register_export.py::test_an_unedited_export_uploaded_again_changes_nothing`
- `community/tests/test_register_export.py::test_each_conflict_can_use_the_files`
- `community/tests/test_register_export.py::test_each_conflict_keeps_the_portals_by_default`
- `community/tests/test_register_export.py::test_only_the_board_downloads_the_register`
- `community/tests/test_register_export.py::test_the_export_is_the_template_format_with_every_current_owner`
- `community/tests/test_register_export.py::test_the_import_page_offers_the_download`
- `community/tests/test_register_export.py::test_the_importers_own_home_offers_no_choice`
- `community/tests/test_register_export.py::test_the_lot_address_service_is_board_only_and_audited`
- `community/tests/test_register_export.py::test_the_owners_are_never_changed_by_an_import`
- `community/tests/test_register_export.py::test_using_the_files_contact_details_asks_for_a_fresh_check`
- `community/tests/test_register_export.py::test_values_are_shown_to_the_board_only_on_the_check_page`
- `community/tests/test_register_homes.py::test_a_collection_stage_needs_an_owner`
- `community/tests/test_register_homes.py::test_a_couple_sharing_one_email_is_accepted`
- `community/tests/test_register_homes.py::test_a_home_still_being_built_has_no_address_yet`
- `community/tests/test_register_homes.py::test_a_home_with_both_an_empty_row_and_owner_rows_is_refused`
- `community/tests/test_register_homes.py::test_a_later_upload_adds_the_address_and_a_blank_never_wipes_one`
- `community/tests/test_register_homes.py::test_a_shared_email_across_two_homes_is_the_same_person_as_today`
- `community/tests/test_register_homes.py::test_a_shared_email_note_never_reaches_the_audit`
- `community/tests/test_register_homes.py::test_address_only_rows_make_homes_without_owners`
- `community/tests/test_register_homes.py::test_an_empty_row_for_a_home_with_owners_changes_nothing`
- `community/tests/test_register_homes.py::test_homes_without_owners_round_trip_through_the_export`
- `community/tests/test_register_homes.py::test_instruction_sheet_explains_joint_owners_and_homes_without_owners`
- `community/tests/test_register_homes.py::test_no_letter_for_a_home_with_no_address_and_no_mailing_address`
- `community/tests/test_register_homes.py::test_owner_columns_need_the_name_and_date_as_before`
- `community/tests/test_register_homes.py::test_owners_added_later_are_a_normal_import_onto_the_empty_home`
- `community/tests/test_register_homes.py::test_small_address_differences_on_one_home_are_the_same_address`
- `community/tests/test_register_homes.py::test_the_address_key`
- `community/tests/test_register_homes.py::test_the_same_owner_twice_is_skipped_with_a_note`
- `community/tests/test_register_homes.py::test_truly_different_addresses_on_one_home_are_a_problem_naming_both`
- `governance/tests/test_ownerless_homes.py::test_a_formal_vote_leaves_out_homes_without_owners_when_it_opens`
- `governance/tests/test_ownerless_homes.py::test_an_election_leaves_out_homes_without_owners_when_voting_opens`
- `governance/tests/test_ownerless_homes.py::test_an_open_vote_keeps_its_snapshot`
- `governance/tests/test_ownerless_homes.py::test_every_denominator_uses_the_helper`
- `governance/tests/test_ownerless_homes.py::test_meeting_quorum_counts_homes_with_an_owner_on_the_meeting_date`
- `governance/tests/test_ownerless_homes.py::test_pages_show_how_many_were_not_counted_and_never_which`
- `governance/tests/test_ownerless_homes.py::test_the_live_fallback_counts_homes_with_an_owner`
- `governance/tests/test_ownerless_homes.py::test_votes_opened_before_this_rule_show_no_line`
- `ledger/tests/test_ownerless_homes.py::test_a_co_owner_added_is_never_prorated`
- `ledger/tests/test_ownerless_homes.py::test_a_first_owner_after_the_month_was_posted_is_charged_at_once`
- `ledger/tests/test_ownerless_homes.py::test_a_first_owner_is_charged_by_day_for_the_first_month`
- `ledger/tests/test_ownerless_homes.py::test_a_past_first_month_is_not_back_charged_but_the_note_says_what_it_was`
- `ledger/tests/test_ownerless_homes.py::test_a_sale_is_never_prorated`
- `ledger/tests/test_ownerless_homes.py::test_an_owner_from_the_first_of_the_month_is_charged_that_month`
- `ledger/tests/test_ownerless_homes.py::test_an_owner_never_sees_the_note`
- `ledger/tests/test_ownerless_homes.py::test_charges_begin_with_the_first_period_on_or_after_the_start`
- `ledger/tests/test_ownerless_homes.py::test_every_charge_generator_follows_the_rule`
- `ledger/tests/test_ownerless_homes.py::test_go_live_address_only_then_owners_with_old_deeds_are_ordinary_owners`
- `ledger/tests/test_ownerless_homes.py::test_half_cents_round_up`
- `ledger/tests/test_ownerless_homes.py::test_no_back_charge_when_an_owner_with_an_old_deed_date_arrives`
- `ledger/tests/test_ownerless_homes.py::test_no_late_fee_for_a_home_without_an_owner`
- `ledger/tests/test_ownerless_homes.py::test_no_monthly_charge_for_a_home_without_an_owner`
- `ledger/tests/test_ownerless_homes.py::test_no_special_assessment_installment_for_a_home_without_an_owner`
- `ledger/tests/test_ownerless_homes.py::test_no_special_assessment_late_fee_for_a_home_without_an_owner`
- `ledger/tests/test_ownerless_homes.py::test_nothing_is_prorated_before_the_portals_charges_began`
- `ledger/tests/test_ownerless_homes.py::test_only_the_monthly_charge_is_prorated`
- `ledger/tests/test_ownerless_homes.py::test_posted_and_missed_checks_count_only_homes_with_an_owner`
- `ledger/tests/test_ownerless_homes.py::test_prorated_cents`
- `ledger/tests/test_ownerless_homes.py::test_the_board_message_counts_homes_without_owners`
- `ledger/tests/test_ownerless_homes.py::test_the_helper_counts_homes_with_an_owner_on_a_date`
- `ledger/tests/test_ownerless_homes.py::test_the_home_page_tells_the_board_about_earlier_months`
- `ledger/tests/test_ownerless_homes.py::test_the_setting_is_on_the_charge_step_and_the_board_is_told`
- `ledger/tests/test_ownerless_homes.py::test_the_setting_switches_proration_off`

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

## Manual check 3 (id suggestion "upload an address-only register with joint owners")

On the POC as a board member: upload a register with two homes as address-only rows (one with a blank address), a couple on one home sharing an email with "Lane" on one row and "Ln" on the other, and one row repeated. The check page shows "2 homes without owners yet", a note that the email went to the first owner, a note that the repeat was skipped, and no problems; the blank-address home shows as "Lot N (no address yet)". Import. Post this month's charge: the run's message says "2 homes without owners: no charge". Open a vote: the turnout card says "2 homes without owners are not counted". Then record a first owner on one of those homes with a start date in this month: its first charge reads "(Prorated: N of M days)". Try to print a letter to the blank-address home's owner without a mailing address: it is refused naming the home.

## Manual check 2 (id suggestion "download the current register, edit it and upload it again")

On the POC as a board member, Import homes and owners → Download the current register (.xlsx). Open it in Excel: the Register and Instructions sheets, one row per owner, no formulas, phones and ZIP codes intact. Upload it unedited: "Nothing to change". Then edit one home's address, one not-signed-up owner's email, a phone, a mailing address, a joint owner's type to trust and one home's owner name; upload. Check the conflicts table shows both values side by side, each starting at "Keep the portal's (recommended: it is the up-to-date record)", the owner-name row has only the transfer link, and a signed-up owner's email has no choice. Choose "Use the file's" for the email and the address, Import: you are asked for your passkey or app, then it finishes; the done page lists what was changed and what was kept; the person's page shows the new email; the owner whose mailing address changed gets the usual notice. On a phone, check the conflicts table stacks and the choices are easy to tap.

## Manual check (for regression/manual.yaml, id suggestion "fill in missing emails by uploading the register again")

On the POC as a board member: Homes and owners → Import homes and owners. Upload a register (fictional) for homes that already have owners, without emails; then add emails to two owners in your copy, change one home's owner name (as if sold) and upload again. Check: the headline reads "2 emails to add" and "1 conflict to look at"; the conflict names only the lot ("the owners in the file differ ... record the sale as a transfer on the home's page"); the table shows "Already has owners: 1 email to add" and "a conflict to look at"; Import adds the two emails and the done page lists the conflict again. Then open Invitations: the "No email on record: add it" badge opens the person's Email on record box; save an email (it asks for your passkey or app first), send the invitation, change the email again and confirm the first link says it is no longer valid. Sign up as that owner and confirm their page now shows the email read-only with "This owner has signed up; their email is theirs to change." On a phone, check the Email on record card and the conflicts box fit without sideways scrolling.
