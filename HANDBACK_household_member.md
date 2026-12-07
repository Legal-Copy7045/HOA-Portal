# Handback: Household member rename (b083)

Branch `claude/b083-household-member` (no PR, no VERSION/CHANGELOG/CLAUDE.md/ids/manual.yaml/RUNS.md edits).

## What changed
- Wording "Authorized contact(s)" / "Contact (authorized)" -> "Household member(s)" in about 57 files: choice labels (`ContactKind`, `CapacityKind.CONTACT` -> "Household member for a home", signature text "Household member for <address>"), People list chip and filter ("Household members and tenants"), role map, templates, help, demo persona, docs/manual, glossary, docs/claude, regression catalogue/profile/README, and code comments.
- New help text on adding one (`CONTACT_KIND_HELP`, shown beside the Kind picker): "Someone who lives at the home but isn't on the deed, such as a partner. They can see and pay the account, raise requests and use the community pages; they don't vote or apply to the ARC." Checked against `core/policy.py` (ACCOUNT_VIEWERS, payments.pay, request.submit, no vote.cast). I left out "owners' legal notices": policy.py has no rule I could verify for it.
- Migrations (label-only AlterField, no data change): arc 0020, community 0044, documents 0014, governance 0034, ledger 0066 (all `*_household_member_label`).
- Untouched on purpose: DB values, permission names, URLs, audit names, old migrations, CHANGELOG, docs/decisions.md history. `community/services.py` and `register_import.py` not edited (a docstring there still says "authorized contact"; not visible to users).
- docs/decisions.md: addendum under D18. Catalogue entry in `regression/catalogue/people_homes_roles.yaml`.

## Tests
- New: `community/tests/test_household_member_wording.py::test_choice_labels_and_help`, `::test_no_user_facing_template_or_text_says_authorized_contact`.
- Updated old-wording assertions: community/tests/test_people_homes_roles.py, test_owner_help.py, and others touched by the rename.
- `regression/run.py --stage ci` after `ruff format`: see result below.

## Notes for the coordinator
- The People filter "Household members and tenants" also contains view-only contacts (it is the old "contacts" bucket); wording is as the owner asked, but slightly narrower than its content. Consider "Household members, contacts and tenants".
- Migration numbers may collide with the other 0.83.0 branch; renumber on merge if so.

## Manual check
Board -> a home's account -> add a person: the Kind list shows Household member / View-only contact / Tenant with the new help line. Board -> People: chip "Household member", filter "Household members and tenants".

## Results
- Targeted pytest (people roles, owner help, wording, surveys, events 077, dashboard, own matters, US English): 216 passed. The full multi-app run exceeded the 30 min background limit and was stopped, so it is not run to completion here; CI on Bruce should cover the rest.
