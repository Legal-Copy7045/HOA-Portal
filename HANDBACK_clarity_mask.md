# Hand-back: clarity_mask (0.79.0)

Branch `claude/b079-clarity-mask`, based on `origin/claude/integ-078`. The work is in 1767d1c, then a merge of the newer `origin/claude/integ-078` (8736bc5); the last commit updates this file.

## What was built

### A) Clarity masking choice
- `CommunityProfile.clarity_masking` (migration `community/0043_clarity_masking`), with two choices: **Strict** (the default, today's behavior) and **Show the portal's own wording**. Anything else stored reads as Strict.
- It is saved on the existing Microsoft Clarity settings page with the same permission (`clarity.manage`: one board member or the sysadmin). `clarity.save(masking=...)` accepts only the two values. The change is audited as `community.clarity_changed` with `setting: clarity_masking` and `masking: <value>`. The board is emailed with a new notice kind, `clarity_masking_changed` (subject "Microsoft Clarity masking setting changed").
- `<body>` keeps `data-clarity-mask="True"` in both modes. In the wording mode, `data-clarity-unmask="True"` is added only through an allow-list:
  - `{% clarity_unmask %}` on: menu labels and section headings, the Board/Owner switch words (not its counts), phone tab labels and Menu, the Board badge, "Skip to content", "My profile" and "Sign out";
  - fixed `h2`/`h3`/`summary`/`button` wording with no template variables on the board and homeowner dashboards, the event page and the committee page;
  - `{% clarity_field %}` in `templates/django/forms/field.html`, on a form label or help text only when it equals what the form class declares. A label set at run time (a lot, an amount, a survey question) or a field added at run time stays masked. The checkbox input now sits outside its unmasked label text.
- Always masked: inputs, selects and textareas, `h1`, page titles, breadcrumbs, the person's name in the sidebar, counts, messages, tables, lists and cards.
- Excluded pages are unchanged in every mode. HTMX partials never carry unmask. Forms rendered outside a page never carry it either (the per-request cache, `core.request_cache`, is used; it fails closed).
- The settings page tells the owner which Clarity dashboard mode to pick: "In Microsoft Clarity, leave Settings, Masking on Strict: Microsoft says the portal's own masking marks override the dashboard, so the choice above takes effect either way and anything the portal has not marked stays masked. Do not add unmask rules in Clarity's dashboard: those can override the portal and show parts of a page."
- Where that sentence comes from: learn.microsoft.com was unreachable from this sandbox, so the sentence rests on Microsoft's documentation as quoted in search results. Those say `data-clarity-unmask` and `data-clarity-mask` "override anything set on the Clarity website", and that the dashboard can set element unmask rules.
- The Help page and the Setup guide step (`site_use`) describe both modes.

### B) `--static-bypass <host>` in `infra/cloudflare/apply.py`
- Makes a separate Access application for `<host>/static` with one bypass policy that includes everyone. It shares a new `_bypass_item` helper with the healthz bypass; the healthz behavior and output are unchanged.
- Only for a host also given as `--dev-host`, and refused at parse time with `--production`.
- REFUSED (nothing changes) when the host has no whole-site Access application. It is not tied to the test site's app id, so it works for portal-dev.
- Shows CHANGE/OK in the dry run and is idempotent. A `/static` app whose policies are not exactly one bypass is put back to one bypass.
- Outside the drift check's email-list rule, because that check reads only the whole-site and `/ops/` apps. A test covers this.
- Docs: a paragraph in `docs/claude/deployment.md`, the sysadmin manual's Cloudflare section (`docs/manual/sysadmin-setup.md`), and the Clarity line in `docs/claude/security.md`.
- apply.py was **not** run against the real Cloudflare account.

## Owner choices made (conservative)
- There is no "show everything", Relaxed or Balanced option. The coordinator should ask the owner separately whether residents' names, addresses or amounts may ever go to Microsoft.
- The association name in the sidebar brand stays masked, and so do counts, even in the wording mode.
- Page wording is unmasked only on the four pages the brief named (both dashboards, the event page, the committee page) plus all menus and all form labels and help text the form classes declare. Other pages show only menus and form labels; their headings and buttons stay masked until marked. More pages can be marked later with `{% clarity_unmask %}` on fixed-text elements.
- A masking change sends its own board email kind (`clarity_masking_changed`), so the email names the masking setting. Switching Clarity on or off and changing the ID still send `clarity_changed`.

## New lines for regression/ids/unit.yaml (unnumbered)
- "community/tests/test_clarity_masking.py::test_strict_is_the_default"
- "community/tests/test_clarity_masking.py::test_a_board_member_chooses_the_wording_mode_audited_and_board_told"
- "community/tests/test_clarity_masking.py::test_the_board_email_names_the_masking_setting"
- "community/tests/test_clarity_masking.py::test_the_sysadmin_may_choose_it"
- "community/tests/test_clarity_masking.py::test_others_may_not_change_masking[owner]"
- "community/tests/test_clarity_masking.py::test_others_may_not_change_masking[manager]"
- "community/tests/test_clarity_masking.py::test_others_may_not_change_masking[auditor]"
- "community/tests/test_clarity_masking.py::test_others_may_not_change_masking[arc]"
- "community/tests/test_clarity_masking.py::test_only_the_two_choices_are_taken[relaxed]"
- "community/tests/test_clarity_masking.py::test_only_the_two_choices_are_taken[balanced]"
- "community/tests/test_clarity_masking.py::test_only_the_two_choices_are_taken[everything]"
- "community/tests/test_clarity_masking.py::test_only_the_two_choices_are_taken[<b>]"
- "community/tests/test_clarity_masking.py::test_an_unknown_stored_value_reads_as_strict"
- "community/tests/test_clarity_masking.py::test_saving_without_a_masking_choice_keeps_it"
- "community/tests/test_clarity_masking.py::test_the_settings_page_offers_the_choice_and_names_the_dashboard_mode"
- "community/tests/test_clarity_masking.py::test_strict_renders_no_unmask_anywhere[owner]"
- "community/tests/test_clarity_masking.py::test_strict_renders_no_unmask_anywhere[board]"
- "community/tests/test_clarity_masking.py::test_switched_off_renders_no_unmask_even_in_the_wording_mode"
- "community/tests/test_clarity_masking.py::test_homeowner_dashboard_shows_menus_and_masks_the_records"
- "community/tests/test_clarity_masking.py::test_board_dashboard_masks_names_addresses_and_amounts"
- "community/tests/test_clarity_masking.py::test_the_board_switch_words_are_shown_but_never_a_count"
- "community/tests/test_clarity_masking.py::test_an_event_page_masks_its_title_place_and_people"
- "community/tests/test_clarity_masking.py::test_a_committee_page_masks_its_name_and_members"
- "community/tests/test_clarity_masking.py::test_a_committee_page_for_someone_else_stays_out_of_scope"
- "community/tests/test_clarity_masking.py::test_page_titles_and_breadcrumbs_stay_masked"
- "community/tests/test_clarity_masking.py::test_a_setting_change_shows_on_the_next_page_load"
- "community/tests/test_clarity_masking.py::test_an_htmx_partial_never_carries_unmask"
- "community/tests/test_clarity_masking.py::test_excluded_pages_load_no_clarity_in_the_wording_mode[my_account]"
- "community/tests/test_clarity_masking.py::test_excluded_pages_load_no_clarity_in_the_wording_mode[documents]"
- "community/tests/test_clarity_masking.py::test_excluded_pages_load_no_clarity_in_the_wording_mode[voting]"
- "community/tests/test_clarity_masking.py::test_excluded_pages_load_no_clarity_in_the_wording_mode[inbox]"
- "community/tests/test_clarity_masking.py::test_excluded_pages_load_no_clarity_in_the_wording_mode[keys_connections]"
- "community/tests/test_clarity_masking.py::test_excluded_pages_load_no_clarity_in_the_wording_mode[search]"
- "community/tests/test_clarity_masking.py::test_form_labels_from_the_form_class_are_shown_and_record_labels_masked"
- "community/tests/test_clarity_masking.py::test_form_labels_stay_masked_in_strict_and_outside_a_page"
- "community/tests/test_clarity_masking.py::test_the_unmask_tag_is_empty_without_the_page_flag"
- "community/tests/test_clarity_masking.py::test_the_help_page_describes_the_wording_mode"
- "community/tests/test_clarity_masking.py::test_the_setup_guide_step_names_the_masking_choice"
- "core/tests/test_cloudflare_edge.py::test_a_dev_hosts_static_files_get_a_bypass_beside_its_whole_site_app"
- "core/tests/test_cloudflare_edge.py::test_the_static_bypass_works_for_any_protected_dev_host_not_only_the_test_site"
- "core/tests/test_cloudflare_edge.py::test_a_static_app_that_is_not_one_bypass_is_put_back"
- "core/tests/test_cloudflare_edge.py::test_no_static_bypass_on_a_host_without_a_whole_site_app"
- "core/tests/test_cloudflare_edge.py::test_the_static_bypass_is_never_for_production_or_a_host_not_given_as_dev"
- "core/tests/test_cloudflare_edge.py::test_the_static_bypass_is_not_drift_for_the_email_list_check"

## regression/manual.yaml entries
```yaml
- key: clarity masking strict replay
  check: "With Clarity on and Masking set to Strict, a replay of a portal-dev page in Clarity shows every word as masked blocks and nothing typed (MAN-600)."
  steps: "Board login; Settings > Microsoft Clarity: Strict, Save; open the dashboard and an event page; in Clarity, open the new recording (allow up to an hour)."
  last: "not done yet"
- key: clarity masking wording replay
  check: "With Masking set to Show the portal's own wording, a replay shows the menus, section headings, buttons and form labels, while names, addresses, amounts, event titles, page titles and everything typed stay masked, on desktop and phone (MAN-601)."
  steps: "Board login; Settings > Microsoft Clarity: Show the portal's own wording, Save; Clarity dashboard Settings > Masking left on Strict; open the board dashboard, an event page, a committee page and the homeowner dashboard (phone too); check the recordings."
  last: "not done yet"
- key: portal-dev styling files past access for clarity
  check: "After the coordinator runs the Cloudflare plan with --static-bypass portal-dev..., a Clarity replay of portal-dev is drawn with the portal's styling, a private window can fetch /static/css/site.css without Access, and any page (for example /) still asks for Access first (MAN-602)."
  steps: "Run the plan as a dry run (CHANGE line), then with --apply (second run OK); private window: /static/css/site.css loads, / shows the Access login; open a new Clarity recording."
  last: "not done yet"
```

## CHANGELOG lines
- Microsoft Clarity has a Masking choice: Strict (everything masked, as before) or Show the portal's own wording, which lets recordings show the menus, headings, buttons and form labels while names, addresses, amounts and everything typed stay masked. A board member or the sysadmin changes it; the board is emailed.
- The test portal's styling files can be let past Cloudflare Access (a sysadmin edge option), so Clarity recordings of the test portal show the real page layout. Pages, sign-in and records stay behind Access.

## Tests run
- `community/tests/test_clarity_masking.py`: 38 passed (44 node ids including parameters).
- `community/tests/test_clarity.py`: 772 passed (unchanged by this work, re-run).
- `core/tests/test_cloudflare_edge.py`: 34 passed (6 new).
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `ruff format --check .`: clean. `ruff check .`: one E501 in `community/tests/test_config_transfer.py:32`, which was already on the base branch and is not part of this work.
- Full suite (`pytest -n 4`, 34 min): 13,825 passed, 6 skipped, 17 failed. All 17 were the masked-copy and keep-config checks on `analytics.SearchWord` (`core/tests/test_maskcopy.py`, `core/tests/test_keep_config.py`, `accounts/tests/test_phone_signin.py`). They were caused by the base branch and fixed by its later commit 8736bc5. After merging it, those three files and the new masking tests pass (139 passed). `makemigrations --check` reports no changes.

## Left undone
- No `{% clarity_unmask %}` marks on pages other than the four named.
- The manual checks MAN-600..602 are open. MAN-603..609 are unused.
- learn.microsoft.com could not be fetched from here. If the owner wants the dashboard sentence checked against the page itself, someone should read it once.
