# Hand-back: claude/b088-manager-records (0.88.0, owner feedback 2026-12-08)

Branch `claude/b088-manager-records` from `origin/claude/integ-0870` (570c4c6), with its newer head a4e478d merged in (as asked). No PR, no VERSION,
CHANGELOG, `regression/ids/`, `regression/manual.yaml` or `RUNS.md` edits: the IDs and manual checks
to issue are in `HANDBACK_manager_records_088_ids.yaml`. Migration: **documents 0015** only
(operations 0025 and core 0042 unused). Decisions written as **D187-D191** in
`docs/decisions.md` (renumber at integration if another 0.88.0 branch took them).

## 1. Resale certificate missing from the board's and manager's to-do (bug)

**Cause.** `core/my_items.py` had no provider for `ResaleRequest` at all, and `request_resale`
told nobody. The Finance overview's Resale certificates card counted the open requests, but only on a
page nobody was sent to.

**Fix.**
- My items area **Resale certificates** for everyone with `resale.manage` (board, manager), never on
  their own home (D65): "Resale certificate #N (seller name, home)", "Start preparing it" / "Issue the
  certificate" with the § 5407 deadline (`resale.deadline_days`), red when overdue. A legal area
  (`LEGAL_AREAS`: never left off a shortened list such as the dashboard). `nav="resales"`, so it counts
  on the Finance overview's Resale certificates card and that menu bubble.
- `request_resale` emails a `[Board]` notice to whoever must act (`core.manager_routing.tell_who_must_act`:
  permission holders less own matters, digests respected, never the asker; no names in the subject).

**Audit of every owner-initiated request type** (who must act, and do they see it):

| Request | Who must act | My items before | Now |
|---|---|---|---|
| Resale certificate | board + manager | **missing** | added |
| Records request | board + manager | yes (title "#N" only) | + who asked, home, step |
| Question / problem | board + manager | yes | unchanged |
| ARC application | manager (else board, D188) | yes | routing change only |
| Account change (contacts, owners, rename) | board | yes | unchanged |
| Common-area booking | board + manager | yes (feature on) | unchanged |
| **Meeting topic request** | board | **missing** | added (Board agenda area) |
| Can't sign in (setup link) | board | yes | unchanged |
| Vendor onboarding form | board, not the link's sender | yes | unchanged |
| Expense claim (committee) | board | yes | unchanged |
| Vendor review / report | moderators | yes (existing tests) | reasoned in the guard |
| Delivery choice, consent, texts, RSVP, survey, ballot, payment | nobody approves | n/a | reasoned in the guard |

**The persona check that would have caught it** (`regression/scenarios/test_who_must_act_088.py`,
function `routing.who_must_act`, 25 tests): each case makes its matter the way its page does, then
reads **every** persona's My items: present (once, on the board side, and counted in the badge total)
exactly for those who must act, absent for everyone else; the My items page lists it for one of them.
Run with a manager and with no manager. A guard (`test_every_owner_side_permission_is_routed_or_reasoned`)
classifies every permission held by an owner, household member, tenant, former owner or committee
member: each is a case or carries a reason in `NOTHING_WAITS`, so a new kind of request fails until it
is checked. Run against the old `core/my_items.py` it fails on exactly the resale certificate (both
cases, both manager variants) and the topic request.

**Why the existing suite missed it.** The resale scenario
(`test_area_bank_payments.py::test_the_resale_certificate_the_owner_asks_for_states_the_same_labelled_reserve`)
walked the owner's request and the manager issuing the PDF, asserting the certificate's figures; the
manager reached the page by its address, not from a to-do. My items assertions in the suite were
written function by function, only where the author thought of the to-do, and nothing asked, for
every request type, "who must act, and do they see it?". The matrix decided each persona per function
(allowed/refused/n.a.), which checks permissions, not routing: a request nobody is told about passes
every permission check.

## 2. No manager: the manager's work goes to every board member

`core/manager_routing.py` (D188): `manager_serving()` (an open manager role with an active login;
`operations.services.manager_serving` now delegates to it), `who_words()` and `who_must_act()`.
- **My items and emails**: every manager step is a permission the board also holds, and staff items and
  notices are addressed by permission, so they already reach the board; with no manager they reach
  only the board (recused members left out). Checked per case in the persona file's no-manager run.
- **The one single-role to-do**, the ARC completeness check (WD-BOARD-029): manager, else **the
  board** (it was the committee), else the committee when every board member is recused.
  **Owner to confirm** (listed below).
- **"Next:" lines** on every stage tracker: "The manager: …" reads "The board: …", "The board or
  manager" reads "The board", "The manager or a board member" reads "A board member", "The treasurer
  or manager" reads "The treasurer or another board member" (core/workflow.py `_who_words`).
- The manager-never-decides rule is untouched; nothing is granted.

## 3. Records requests

- **Who it comes from**: the staff side shows the requester's name and the homes they own today
  (`governance.services.requester_homes`), in the page header and in My items; never on the
  requester's own view.
- **Aligned steps**: one row of equal-width buttons (`.rr-actions`, a grid; a step that needs a box
  opens it below the row). Acknowledge is one click; Deny… opens a required reason; Mark fulfilled is
  one click when documents are shared, else Mark fulfilled… asks "How were the records provided?".
  The generic shared note box is gone from this page (0.86.0's request-page pattern: no box where none
  is needed). `RECORDS.fulfil` no longer requires a note in the workflow; `take_records_step` requires
  one only when nothing is shared.
- **Documents from the portal**: Documents shared with … card (board, manager; open requests only;
  never on one's own household's request, D65, refusal audited). Only documents the requester can
  already open are offered and accepted (`Document.objects.for_user(requester)`; without a login, the
  owner-wide documents). Append-only `documents.RecordsRequestDocument` (linked / removed rows; model,
  trigger, runtime grants; migration documents 0015); audited `records_request.document_shared` and
  `_unshared` (ids only). The requester sees them on their request; the fulfilled email lists each
  title and link.
- **Emails to the requester** at Acknowledge (received, due date), Fulfilled (documents and any
  note) and Denied (the reason); staff emailed when a request arrives. § 5316 clock unchanged.

## 4. No seat type or "appointed by" (coordinator follow-up, owner 2026-12-08)

"Remove the Appointed by and Seat Types - the declarant isn't a factor anymore." (D190)
- The person page's Record a board seat asks only the term and citation; new seats are stored
  `owner_elected` (`record_board_seat` / `propose_board_seat` default; elections already owner-elected).
- Grant ARC, auditor or manager role no longer asks "Appointed by"; an ARC member is stored
  `appointed_by=board` (`grant_role`).
- Not shown anywhere: person page seat list, the merged-person page, the merge preview note, the
  setup wizard's people step, the directory's board cards, a person's data export.
- Stored values kept (fields and choices kept, unused in the UI; no data changed, no migration).
- Kept on purpose: the D66 "seat without a home" My item still reads owner-elected seats (all new
  seats). Widening it to every seat would have flooded the fresh-start demo, whose first board owns no
  homes; its seats stay stored declarant-appointed as history and the demo's words say "a first board".
- No governing rule, wizard step or help text treated the declarant as live beyond these labels
  ("turnover" in ledger/signers.py is board turnover, unrelated).
- Persona scenarios: `test_no_declarant_088.py` (function `people.no_declarant`); docs: board.md,
  README.md, operations.md manuals, docs/claude authorization.md and operations.md.

## 5. End-to-end hand-off flows (coordinator follow-up, owner 2026-12-08)

`regression/scenarios/flows.py` and three files, each flow walked through the pages actor by actor
and run twice (manager serving / none). After every step `flows.handed_to` checks that exactly the
next actors have it waiting in My items (board side, listed on the My items page) and open it, and
that no other persona with a login does; emails and Paper mail letters are asserted where sent.
- `test_flow_requests_088.py`: owner question (ask, reply, owner reply, resolve, reopen), resale
  certificate (request, prepare, issue, the owner told and downloading the PDF), records request
  (ask, acknowledge, share a document, fulfil, the owner opens it; a board-only document never offered).
- `test_flow_arc_accounts_088.py`: ARC (draft, submit, completeness check: manager or with none the
  whole board, reviewers, neighbors emailed and the paper neighbor's printed form, two matching
  votes, the applicant's decision email and letter); account change (added contact approved; a
  co-owner rename through "Are you trying to change ownership?", Yes opening the deed-change request,
  Same person sending it flagged, declined with a note).
- `test_flow_vendor_comms_money_088.py`: vendor onboarding (invite, form, board approvals per the
  approval rule, active), owner notice (draft, another board member approves, emails plus queued
  paper letters, Paper mail waiting until marked mailed), expense claim (claim, approvals, paid by
  transfer), refund disbursement (proposed, approved, check written).

**Hand-off gaps the flows found, fixed with unit tests:**
- Resale certificate: the requester and the form's "Email for updates" were never told it was issued
  or canceled (`ledger.services._tell_resale_requester`; no PDF attached, as comms.md says).
- Account change: the owner who asked was never told the board's decision, only shown it on My home
  (`community.services._tell_change_requester`, with the board's note).
- Vendor onboarding: nobody was told a vendor became active (the inviter is now emailed); the board's
  "form submitted" email always said two approvals, now the approval rule's count.
- Expense claims: the claimant was never emailed; now at final approval, decline (with the reason)
  and payment by transfer (`operations.reimbursements.tell_claimant`).

**Not covered, for the coordinator to decide:** a claim paid by check from the Checks page does not
email the claimant (transfer path only); the vendor itself gets no activation email (the inviter
does); a refund's former owner is never notified; no reviewer-vote reminder exists in the product
(only neighbor reminders); there is no separate owner page named "Request a transfer to a new owner"
(the rename prompt's "Yes, start an ownership change" is the route, walked).

## Questions for the owner

1. **Board-only documents** (asked in the brief): not offered. Sharing one with a single requester
   would widen that document's access for one person; today the board publishes it to owners (or to
   that home) first. Want a deliberate "share this board-only document with this requester" (a second
   board member? recorded and audited)?
2. **ARC completeness check with no manager**: now the board, per "all Manager activities should
   default to all board members"; before it was the ARC committee. Keep, or committee first?
3. **New emails**: staff get a `[Board]` email when a resale certificate or records request arrives;
   requesters get an email at each records step, at a resale certificate's issue or cancel, at an
   account change decision and at an expense claim's approval, decline and payment; a vendor's
   inviter when it is active. Board notices follow the digest settings. OK?
4. **D66 seat-without-a-home check** still reads owner-elected seats only (see item 4). Widen to
   every seat (the fresh-start demo's first board would then show "End the seat" items)?

## Tests (this session, local Postgres 16, 4 cores; the gate on commit before the main merge, which changed no file)

- Persona suite in CI's form on databases migrated from zero (`pytest regression/scenarios --shard K/2
  -n auto --dist worksteal`): shard 0/2 3,181 passed + 1 quality-bar failure (the vendor flow's refusal
  lacked a nothing-changed assertion; fixed and rerun green with the quality guard), shard 1/2 3,182
  passed.
- Changed areas: every test file the affected-tests tool selected plus every file naming the changed
  code, templates or strings (389 files, `SIM_SMOKE=0` as CI's pull-request jobs): 13,522 passed,
  4 skipped, 0 failed.
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail. ruff check and format clean.
- `test_who_must_act_088.py` against the old `core/my_items.py`: fails on exactly the resale
  certificate (both cases, both manager variants) and the topic request.
- origin/main (v0.87.0) merged last: its tree equals the integration head already merged and tested,
  so the merge commit changes no file.

## Files

- New: `core/manager_routing.py`, `documents/migrations/0015_records_request_documents.py`,
  `regression/catalogue/manager_records_088.yaml`, `regression/scenarios/test_who_must_act_088.py`,
  `core/tests/test_manager_routing_088.py`, `ledger/tests/test_resale_items_088.py`,
  `governance/tests/test_records_request_088.py`.
- Changed: `core/my_items.py`, `core/workflow.py`, `arc/services.py`, `operations/services.py`,
  `ledger/services.py`, `governance/services.py`, `governance/views.py`, `governance/urls.py`,
  `documents/models.py`, `audit/actions.py`, `templates/governance/records_request_detail.html`,
  `static/css/site.css`, `core/tests/test_url_matrix.py`, `core/tests/test_stages.py` (a manager
  serves in its wording checks), `governance/tests/test_governance.py`, `regression/scenarios/matrix.py`.
- Docs: `docs/decisions.md` (D187-D189), `docs/claude/ui-navigation.md`, `authorization.md`,
  `governance.md`, `finance.md`; manuals `board.md`, `manager.md`, `owners.md`, `finance.md`.

## Lines for the integrator

- CHANGELOG (0.88.0): resale certificate requests in My items for the board and the manager with the
  deadline, and emailed; owners' meeting-topic requests in the board's My items; a persona check that
  every request reaches whoever must act; no manager: the manager's work goes to every board member;
  records requests show who asked and their home, one row of steps, documents shared from the portal,
  emails to the requester.
- IDs and MAN- checks: `HANDBACK_manager_records_088_ids.yaml`.
