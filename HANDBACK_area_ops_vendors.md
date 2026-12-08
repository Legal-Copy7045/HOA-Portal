# Handback: persona suite, area ops/vendors (B084)

Branch `claude/b084-area-ops-vendors` (from `claude/b083-persona-suite`, merged with its latest).
New file `regression/scenarios/test_area_ops_vendors.py`: **222 scenarios**, all passing
(`pytest regression/scenarios -n auto` green, ruff clean). 14 new `FUNCTIONS` in `matrix.py`;
the 15 area files are removed from `baseline_b083` in `catalogue_map.yaml` (the guard passes).
`BASELINE_MAX` in `test_catalogue_guard.py` is left at 88 so parallel area branches merge
cleanly; the integrator can lower it once all areas are in.

## Areas walked (catalogue file -> function)

| Catalogue file | Function(s) | What the personas prove |
|---|---|---|
| work_order_send, workorders_060 | `ops.work_order_send` | Each board member and the manager send a request for quote (email to the vendor only, PDF attached and read: WO number, "Do not start work...", no owner name; append-only `WorkOrderSend`; audit with mode, no address). After the manager's quote is approved by a board member, the authorized work order (amount "not to exceed", quote file attached, subject says authorized). The manager never approves the estimate. President, treasurer and the director (joint owner since today) are refused on their own home's work order (`policy.own_matter_refused`), another board member sends it. A typed address is saved only when ticked and never replaces one on record. 12 other personas: no send, no PDF (the auditor reads the work order, no send button); anonymous and the vendor go to sign in. |
| vendor_tax_forms | `vendors.w9`, `vendors.1099_list` | The manager, president or treasurer records a paper W-9 (scanned, audited without digits); the recorder can't approve it; other board members approve; only the kind and last four are kept. Masked TIN and the W-9 file only for board members (audited by name); manager page without the number, file 403; others refused. Missing W-9: warning on the invoice, My item for board and manager only, one click emails the vendor a W-9-only link; the **vendor persona** opens the public form by that link and is sent to sign in for the board's page. 1099 list and filing CSV: board and auditor (auditor's CSV has no last four), audited `tax.exported`; manager, sysadmin, owners, tenant, ARC refused. |
| vendor_reviews | `vendors.reviews` | Seven kinds of writer (owners, authorized contact, tenant) write; nothing shows until a board member approves; the writer is emailed; view-only, others and the board read it. View-only, former owner, manager, auditor, sysadmin cannot write (former owner and sysadmin have no review pages). A board member never decides their own review (audited); manager, auditor, ARC, residents, sysadmin cannot decide. Decline needs a reason, the writer is emailed and sees it. Only the writer edits or withdraws (others 404). |
| background_work | `ops.background_runs` | Treasurer or auditor presses Build the year-end package twice: one run, queued for the worker, never built in the page; the status panel reads for the presser and those with `books.package`, 404 for manager, sysadmin, owners, tenant, ARC, former owner; sign-in for anonymous and vendor; the worker's run ends done or in plain words; the panel stops polling. Manager, owner, sysadmin, tenant cannot start it. |
| ops_043, ops_045 | `ops.server_tasks` | Sysadmin restarts the portal (confirmation value, `restart_app` task, audit, 10-minute cool-down) and restores a listed backup right after signing in with the app (path and wrong word refused; board and sysadmin emailed "restore"; manager, auditor, owners not); the board sees it in the task history, an owner gets 403. Everyone else 403 on both pages, nothing queued. A finished task emails its result once, without log lines or addresses; a restore result also goes to the board. |
| ops_050 | `ops.incidents`, `ops.subject_history` | Sysadmin, president or director declare an incident on the page: board and sysadmins emailed (not the manager or owners), never the typed words; the treasurer adds to the timeline; the auditor reads but cannot add; closed with a breach assessment; audit has no typed words. Manager, ARC, owners, tenant, view-only, former owner: 403. Provider test history: sysadmin only. History: residents see their own home only (another home 404), only the owner who raised a request sees its history, a tenant has no home history, a board member's own home reads as the homeowner's (no staff view), a vendor's history is board/manager/auditor only. |
| dashboards_069, dashboard_hub_057, dashboard_plain, owner_home_todos_0642 | `dashboards.modes`, `dashboards.homeowner_home`, `dashboards.staff_start` | Each board member: Board Mode block only (tiles, money at a glance), Homeowner Mode block only (own address, no other home), the switch grants nothing (People and What happened still open). 12 homeowner configurations and contacts: own homes and balance only, no other home's address anywhere, view-only never gets Pay now, the arrears owner sees the amount and Pay in For you to do, What happened 404. Another home's request never shows on someone else's home page. Tenant and former owner: no Pay now, no board parts. Auditor's read-only start (its three links, no to-dos), manager with money at a glance, sysadmin without; What happened per role (ARC without money or requests, sysadmin 404). |
| dashboard_digest_effort_049 | `dashboards.board_digest` | President or secretary choose the weekly digest in My profile; board mail is held, personal mail is not; the digest arrives grouped ("2 board updates in 2 areas", "Vendors (1)", no unsubscribe); a member on Immediately gets nothing. The manager and auditor also have the choice (board and staff mail, `has_board_work`); owners, tenant, view-only and former owner don't, and a forged post changes nothing. |
| owner_help | `help.owner_help` | Getting started steps per role (owners, contacts, tenant, board owners); manager and auditor 403; the sysadmin has their own steps. Treasurer or director save the board's words (escaped, audited, append-only), owners and contacts read them; manager, auditor, owners, ARC refused. Ask the board opens a new request for owners, authorized contacts, tenant and a board member who owns a home; view-only and the manager are told what to do. No help page opens signed out. |
| ops_0650 | `people.profile_home_address` | My profile's "Same as my home's address" shows the street and the town line for the person's own home only; nothing for the manager or a tenant; never another home. |

The parts of ops_043, ops_045 and ops_0650 that are server scripts (compose files, the restore
script, the update agent, the outside watcher) and the board-effort walkthrough pass of
dashboard_digest_effort_049 are tooling with no persona: they stay with their unit tests.

## Bugs

None found. No product code changed, no xfails.

## Observations (not changed; for the owner if wanted)

- A two-home owner's My profile offers only their first home as "Same as my home's address"
  (`community/profile_views.py:_home_address`, `.first()`). The scenario records today's
  behavior; offering each home would be a small UX change.
- The Board emails (digest) choice is offered to the manager, the auditor, ARC reviewers and the
  sysadmin as well as the board (`has_board_work`). The catalogue line says "per board member";
  the code's docstring says "Board or staff". The scenario follows the code.
- A tenant does not see the board's words on the "paying" help page (no paying topic for
  tenants), as designed.

## Not walked, and why

- The committee member's reviews-first dashboard (dashboards_069, third feature) needs an ARC
  request submitted through the ARC workflow; left to the ARC area's scenarios.
- Restore result emails for every task kind, the reseed and the agent side: server tasks without
  a persona difference (unit tests cover them).
- Review photos, merging duplicate businesses and the vendor-review feature switch: board-only
  with no persona difference beyond what the decide scenarios show.

## IDs

`HANDBACK_area_ops_vendors_ids.yaml`: 222 proposed IDs, SCN-923 to SCN-1144 (four digits past
999). Other areas propose IDs in parallel, so the integrator renumbers them into
`regression/ids/`.
