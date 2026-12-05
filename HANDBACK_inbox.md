# Hand-back: inbox (0.77.0 part), branch `claude/b077-inbox`

Branch `claude/b077-inbox`, from origin/main 6e52266 (0.76.1). Last commit: see `git log -1` (this file is in it). No PR opened; VERSION, CHANGELOG.md, CLAUDE.md, regression/manual.yaml, regression/ids/*.yaml and RUNS.md untouched.

## What was built (Monday 2026-12-07 list)

**Item 2: File under type-ahead.** Both "File the selected…" on the Inbox list and "Add to an item" on the email page show matching items as you type (home, person, title or number), 250 ms after typing stops, 2 characters at least; Enter looks up at once instead of sending the surrounding form (on the list that form also files with tags). New GET `inbox_find_items` (`/board/inbox/find-items/?for=bulk|email&email=<id>&q=`) returns a server-rendered piece of the page using the same scoped lookup as Find (`inbox_filing.search`, text cut to 100 characters). `for=bulk` needs `inbox.file_many`; `for=email` needs `inbox.act` and fetches the email through scoping (out of scope 404); feature off 404. Without JavaScript the Find buttons work exactly as before; the 0.74.0 fix stands (GET on the file-under address redirects to the Inbox; tested again). On the email page the sender's own items and the items found are now two forms with the same fields. Script: `static/js/item-find.js` (no innerHTML, inert parse, no inline script; CSP unchanged). Added to the URL matrix and the feature's url_names.

**Item 3: Phishing check** (`comms/inbox_phishing.py`). "Possible phishing" with plain reasons on the Inbox list row and the email page (with "This is a warning only: nothing was deleted or blocked…"). Reasons: look-alike domains vs the association's own (reply address, DEFAULT_FROM_EMAIL, PORTAL_BASE_URL) and known contacts' domains (people, contact methods, vendors) — one letter changed/added/swapped, look-alike letters incl. Cyrillic/Greek and xn-- names, another ending, words added, the real domain inside another; a current board member's name from an address not known for them; the association's / management company's / generic "Board", "HOA", "Treasurer" name from outside the association's domain; the association's own domain not confirmed by the mail server; link words naming another site, or a link to a bare IP; payment/bank-change wording; urgent wording (with another reason); failed or missing sender check. Never deletes, blocks, holds or files. Kept on new append-only `InboxPhishingCheck` (migration comms 0038, trigger installed, scoped through the email, in keep_config and maskcopy) when the reader keeps an email, in its own try (a failure is logged by type only; the read goes on — tested). Emails read before 0.77.0 are checked the first time a page shows them (from the stored original while kept). Logs: email id and reason codes only (tested). Parser now collects HTML links (`Parsed.links`, max 200, words 200 / address 2,048 chars), never stored as they are.

**Item 5(b): publicsuffixlist.** `publicsuffixlist==1.1.2.20261121` pinned with both hashes in `requirements/base.txt`, justified in `requirements/base.in`. `comms/domains.py` (registrable, suffix, label, is_public_suffix; hostile names = no domain). Sender check (`inbox_parse._looks_public_suffix`) now uses the list: never trusts a public suffix incl. private ones (`github.io`, `*.kawasaki.jp`) as a base; a real short domain (`abc.de`) is now a base. Existing co.uk / com.au tests still pass.

**Item 5(a): own household's address.** `inbox_ui.save_address` and the older `propose_save_address` refuse an address already known for the actor (login email included) or anyone sharing their home onto another person: "That address is already known for your own household, so it cannot be saved for another owner. Another board member or the manager can check it." Audited refusal (`policy.own_matter_refused`, action `save_household_address`, ids only). Another board member may still save it (tested).

Docs: `docs/claude/inbox.md` (new "0.77.0" section; the Public Suffix List sentence updated), `docs/decisions.md` (D-PHISHING).

## Owner choices made (conservative; recorded in D-PHISHING)

1. Urgent wording counts only together with another reason (a homeowner's "Urgent: water leak" is not flagged); payment/bank-change wording counts on its own.
2. A missing sender check is a reason (owner listed "failed or missing authentication").
3. The project loads no HTMX library, so the type-ahead follows the existing home picker / vendor suggest pattern (small script fetching a server-rendered fragment) rather than adding HTMX.
4. publicsuffixlist pinned to a release about two weeks old (1.1.2.20261121), not the newest.
5. The type-ahead on the list re-uses `inbox.file_many` (board, manager); the auditor and ARC reviewers get 403 there, as with Find.

## New lines for regression/ids/unit.yaml (integrator numbers them)

- "comms/tests/test_inbox_077.py::test_bulk_type_ahead_shows_matching_items_with_the_file_button"
- "comms/tests/test_inbox_077.py::test_bulk_type_ahead_by_person_name_and_none_found"
- "comms/tests/test_inbox_077.py::test_bulk_type_ahead_limits_the_search_text"
- "comms/tests/test_inbox_077.py::test_bulk_type_ahead_is_refused_to_owners_auditors_and_reviewers[owner_a]"
- "comms/tests/test_inbox_077.py::test_bulk_type_ahead_is_refused_to_owners_auditors_and_reviewers[owner_b]"
- "comms/tests/test_inbox_077.py::test_bulk_type_ahead_is_refused_to_owners_auditors_and_reviewers[auditor]"
- "comms/tests/test_inbox_077.py::test_bulk_type_ahead_is_refused_to_owners_auditors_and_reviewers[arc]"
- "comms/tests/test_inbox_077.py::test_email_type_ahead_finds_other_items_through_scoping"
- "comms/tests/test_inbox_077.py::test_email_type_ahead_none_found_says_so"
- "comms/tests/test_inbox_077.py::test_email_type_ahead_is_refused_to_owners[owner_a]"
- "comms/tests/test_inbox_077.py::test_email_type_ahead_is_refused_to_owners[owner_b]"
- "comms/tests/test_inbox_077.py::test_email_type_ahead_auditor_reads_but_never_acts"
- "comms/tests/test_inbox_077.py::test_email_type_ahead_out_of_scope_email_is_404"
- "comms/tests/test_inbox_077.py::test_type_ahead_is_404_with_the_feature_off"
- "comms/tests/test_inbox_077.py::test_pages_carry_the_type_ahead_and_keep_the_plain_search"
- "comms/tests/test_inbox_077.py::test_the_file_under_address_still_redirects_a_get"
- "comms/tests/test_inbox_077.py::test_the_script_runs_no_markup_of_its_own"
- "comms/tests/test_inbox_077.py::test_registrable_domains_come_from_the_public_suffix_list"
- "comms/tests/test_inbox_077.py::test_look_alike_domains_are_found[0akcreekfarms.org]"
- "comms/tests/test_inbox_077.py::test_look_alike_domains_are_found[oakcreekfarrns.org]"
- "comms/tests/test_inbox_077.py::test_look_alike_domains_are_found[oakcreekframs.org]"
- "comms/tests/test_inbox_077.py::test_look_alike_domains_are_found[oakcreekfarm.org]"
- "comms/tests/test_inbox_077.py::test_look_alike_domains_are_found[oakcreekfarms.com]"
- "comms/tests/test_inbox_077.py::test_look_alike_domains_are_found[oakcreekfarms-billing.org]"
- "comms/tests/test_inbox_077.py::test_look_alike_domains_are_found[secure-oakcreekfarms.net]"
- "comms/tests/test_inbox_077.py::test_look_alike_domains_are_found[oakcreekfarms.org.pay.example]"
- "comms/tests/test_inbox_077.py::test_look_alike_domains_are_found[xn--akcreekfarms-3fk.org]"
- "comms/tests/test_inbox_077.py::test_the_real_domain_and_unrelated_ones_are_not_look_alikes[oakcreekfarms.org]"
- "comms/tests/test_inbox_077.py::test_the_real_domain_and_unrelated_ones_are_not_look_alikes[mail.oakcreekfarms.org]"
- "comms/tests/test_inbox_077.py::test_the_real_domain_and_unrelated_ones_are_not_look_alikes[maplewood.example]"
- "comms/tests/test_inbox_077.py::test_the_real_domain_and_unrelated_ones_are_not_look_alikes[gmail.com]"
- "comms/tests/test_inbox_077.py::test_the_real_domain_and_unrelated_ones_are_not_look_alikes[oak.org]"
- "comms/tests/test_inbox_077.py::test_an_ordinary_checked_email_has_no_reasons"
- "comms/tests/test_inbox_077.py::test_look_alike_sender_domains_are_reasons_in_plain_words"
- "comms/tests/test_inbox_077.py::test_a_board_members_name_from_an_outside_address"
- "comms/tests/test_inbox_077.py::test_the_associations_name_from_an_outside_address[Oak Creek Farms HOA]"
- "comms/tests/test_inbox_077.py::test_the_associations_name_from_an_outside_address[The Board]"
- "comms/tests/test_inbox_077.py::test_the_associations_name_from_an_outside_address[HOA Treasurer]"
- "comms/tests/test_inbox_077.py::test_the_associations_own_domain_not_confirmed"
- "comms/tests/test_inbox_077.py::test_links_whose_words_name_another_site"
- "comms/tests/test_inbox_077.py::test_payment_and_bank_change_wording"
- "comms/tests/test_inbox_077.py::test_urgent_wording_counts_only_with_another_reason"
- "comms/tests/test_inbox_077.py::test_failed_or_missing_sender_check"
- "comms/tests/test_inbox_077.py::test_hostile_input_is_bounded"
- "comms/tests/test_inbox_077.py::test_the_reader_keeps_the_check_with_link_reasons"
- "comms/tests/test_inbox_077.py::test_one_failing_check_never_stops_the_read"
- "comms/tests/test_inbox_077.py::test_parse_reads_links_with_limits"
- "comms/tests/test_inbox_077.py::test_list_and_email_page_show_possible_phishing_with_reasons"
- "comms/tests/test_inbox_077.py::test_an_ordinary_email_shows_no_warning"
- "comms/tests/test_inbox_077.py::test_owners_never_see_the_email_or_its_check[owner_a]"
- "comms/tests/test_inbox_077.py::test_owners_never_see_the_email_or_its_check[owner_b]"
- "comms/tests/test_inbox_077.py::test_auditor_reads_the_warning"
- "comms/tests/test_inbox_077.py::test_board_names_from_the_database"
- "comms/tests/test_inbox_077.py::test_not_checked_email_reason_on_the_page"
- "comms/tests/test_inbox_save_address.py::test_a_household_members_address_is_never_saved_onto_another_owner"
- "comms/tests/test_inbox_save_address.py::test_an_address_of_another_household_is_still_saved"
- "core/tests/test_url_matrix.py::test_owner_a_cannot_reach_owner_b_data[inbox_find_items]"
- "core/tests/test_url_matrix.py::test_anonymous_visitors_are_sent_to_sign_in[inbox_find_items]"
- "comms/tests/test_inbox_auth.py::test_public_suffixes_come_from_the_public_suffix_list"
- "comms/tests/test_inbox_save_address.py::test_the_actors_own_address_is_never_saved_onto_another_owner"

## regression/manual.yaml entries (MAN block MAN-560..569; integrator adds to regression/ids/manual.yaml)

```yaml
- key: inbox file under type-ahead desktop and phone
  check: "On the Inbox list, ticking emails and typing a home, person, title or number in File the selected… shows matching items after a short pause without pressing Find; Enter looks up instead of filing; the same on an email's Add to an item; with JavaScript off the Find buttons still work; nothing needs sideways scrolling at 390 px (0.77.0)."
  steps: "POC with fictional data; board login; Inbox, Other email tab; desktop window and a phone-size window; then the browser with JavaScript off."
  last: "not done yet"
- key: inbox possible phishing on a real look-alike email
  check: "An email sent to the association inbox from a fictional look-alike domain of the association's own (e.g. one letter changed), with a board member's name as the sender name, a link whose words show the association's site but go elsewhere and 'our bank details have changed', shows Possible phishing with those reasons in plain words on the Inbox list and the email page; it is not deleted, blocked or filed; an ordinary email from a known owner shows no warning (0.77.0)."
  steps: "POC test system with the inbox connected; send both emails from fictional test mailboxes; board login; Inbox."
  last: "not done yet"
- key: inbox sender check still passes after the public suffix list
  check: "After updating to 0.77.0 the Association inbox health still says the connection test's email came back checked, and a new email from a known owner still shows Email checked (Hostinger, publicsuffixlist in the sender check)."
  steps: "POC with the inbox connected (Hostinger); Keys and connections, Association inbox, Test the connection; send one fictional owner email; board login, Inbox."
  last: "not done yet"
- key: inbox own household address refused onto another owner
  check: "A board member opening an emailed message sent from their own (or their household's) address and choosing Link to a person with Save this address for another owner sees the plain refusal and nothing is saved; another board member can save it (0.77.0)."
  steps: "POC with fictional data; two board logins; one email from the first board member's own address."
  last: "not done yet"
```
IDs: MAN-560 "inbox file under type-ahead desktop and phone", MAN-561 "inbox possible phishing on a real look-alike email", MAN-562 "inbox sender check still passes after the public suffix list", MAN-563 "inbox own household address refused onto another owner".

## CHANGELOG lines (owner-facing)

### Added
- Inbox: File under now finds items as you type (home, person, title or number), on the Inbox list's "File the selected…" and on an email's "Add to an item"; the Find buttons still work without JavaScript.
- Inbox: emails that look like phishing show "Possible phishing" with the reasons in plain words (a look-alike of the association's or a known contact's domain, a board member's or the association's name from an outside address, a link that shows one site but goes to another, payment or bank-change wording, urgent wording, a failed or missing sender check). It is a warning only: nothing is deleted or blocked.
### Changed
- Inbox: the mail server sender check now uses the Public Suffix List to decide which names belong to the provider.
### Fixed
- Inbox: saving an emailed address onto another owner is refused when that address already belongs to you or your household.

## Catalogue

`regression/catalogue/inbox_077.yaml` (since "0.77.0").

## Tests run and results

- New and directly changed: `comms/tests/test_inbox_077.py`, `test_inbox_save_address.py`, `test_inbox_auth.py`: 102 passed (fresh test database with comms 0038).
- Existing tests touching the changed pages, templates, lists and registries: test_inbox_ui, test_inbox_filing_073, test_inbox_file_under_links_074, test_inbox_speed_074, test_inbox_tags_073, test_inbox_junk, test_inbox_receiving, test_testmail_inbox, test_email_logo, arc test_paper_inbox, core test_url_matrix, test_keep_config, test_maskcopy, test_append_only_coverage, test_us_english, test_no_scripts_on_portal, test_features, test_fresh_registry, test_phone_overflow_071, test_upload_progress, test_image_pins, test_ci_local_runner, community test_setup_wizard_guard: 2,111 passed (-n 4).
- `ruff check .` and `ruff format --check .` (pinned ruff 0.17.6): clean. `python3 regression/run.py --stage ci`: 14 pass, 0 fail (bandit flagged one literal bidi character in a test, fixed to an escape).
- Not run: the whole suite (integrator's run).

## Left undone / for the integrator

- No setup-wizard change: the check adds no setting (the inbox feature step already exists).
- The phishing warning shows for the conversation row's newest email only on the grouped list; each email's page shows its own.
- An Opus security review of this branch (outside input: mail and links) is still due per the roadmap rules.
