# Hand-back: claude/b088-manager-records (0.88.0, owner feedback 2026-12-08)

Branch `claude/b088-manager-records` from `origin/claude/integ-0870` (570c4c6). No PR, no VERSION,
CHANGELOG, `regression/ids/`, `regression/manual.yaml` or `RUNS.md` edits: the IDs and manual checks
to issue are in `HANDBACK_manager_records_088_ids.yaml`. Migration: **documents 0015** only
(operations 0025 and core 0042 unused). Decisions written as **D187, D188, D189** in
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

## Questions for the owner

1. **Board-only documents** (asked in the brief): not offered. Sharing one with a single requester
   would widen that document's access for one person; today the board publishes it to owners (or to
   that home) first. Want a deliberate "share this board-only document with this requester" (a second
   board member? recorded and audited)?
2. **ARC completeness check with no manager**: now the board, per "all Manager activities should
   default to all board members"; before it was the ARC committee. Keep, or committee first?
3. **New emails**: staff get a `[Board]` email when a resale certificate or records request arrives,
   and requesters get an email at each records step. Both follow the digest settings. OK?

## Tests (this session, local Postgres 16, 4 cores)

See "Results" below.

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
