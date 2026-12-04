# Review: ARC township permits and the permit requirement (D172)

- Scope: `git diff v0.72.0...claude/b07x-arc-permits-b` (head 1b9266a), 23 files.
- Reviewer: a fresh, read-only security and bug reviewer (CI-014 style, scoped to the diff). Nothing was fixed. No tests were run (no Postgres in this container); every finding below comes from reading the code.
- Read first: CLAUDE.md, docs/claude/security.md (uploads), authorization.md, governance.md (ARC, D119, D172), docs/decisions.md D172.

## Summary

There are no Critical or High findings. Every path to a full approval through a vote goes through `_vote`, which calls `_require_permit_on_file` under the row lock. That covers the committee, matching votes, the board at a meeting after `refer_if_short`, and appeals. The generic action endpoint refuses decision actions (`DECISION_ACTIONS`). A deemed approval becomes approved pending permit. Uploads go through the scoped `_get`, then `owns_lot` and `arc.submit` (anyone else gets 404), then the open-state check, then `attachments.attach`: type check, scan, private store, and no delete. The permit label cannot be typed on an ordinary attachment: owner uploads go through `add_owner_files`, intake through `arc_attach`, and both are checked. The paper scans use `SIGNED_FORM`. Templates escape everything (no `|safe`). The migration only adds columns. D117 holds: no page names a script or command.

There are 4 Medium findings where the requirement still has a gap, plus Low and Info items.

| ID | Severity | Where | Short |
|---|---|---|---|
| ARCP-01 | Medium | arc/services.py:1802 (`permit_gap`) | A permit the committee **returned** still counts as "on file", so a full approval on appeal is allowed |
| ARCP-02 | Medium | arc/services.py:1767, 1802; with_permit_hints | A permit whose scan is **error, infected on rescan or unscanned** counts as on file, though reviewers cannot open it |
| ARCP-03 | Medium | arc/services.py:214 (`_permit_uploaded`), 1874 (`decide_permit`) | The D119 confirm gives a full approval while a required kind's tagged permit is still missing |
| ARCP-04 | Medium | templates/arc/detail.html:60, arc/views.py CSV | The size the owner gives is **never shown to reviewers**, so an understated size silently removes the requirement |
| ARCP-05 | Low | arc/views.py:339, arc/services.py:2133 | The "Required" list filter uses `.likely` (needed only), so requests with no size given (badge "Permit required") are left out |
| ARCP-06 | Low | arc/services.py:2165, 2191 | A threshold below 0.005 is stored as 0.00, and the size rule then silently becomes "no rule" |
| ARCP-07 | Low (owner decision) | arc/services.py:2148 (`save_project_type`) | One board member can change a rule mid-review, their own home's request included. The audit names only the rule code |
| ARCP-08 | Low | templates/arc/project_types.html:8 | The board's help text still says "nobody is bound by it", which contradicts D172 |
| ARCP-09 | Low (owner decision) | arc/services.py:1851, EDITABLE states | No way to give or correct a size once a request leaves draft or changes requested. A rule added mid-review can only be met with a permit |
| ARCP-10 | Info | arc/permits.py:50, arc/services.py:833 | The service accepts tiny sizes (`1e-100000`), and `show_number` then stores a very long string. The form blocks this; other callers do not |
| ARCP-11 | Info | arc/services.py:1182/2210, documents/attachments.py | Audit: no ARC event names a permit upload (only `attachment.added`). Ids only, so privacy is fine |

## Findings

### ARCP-01 (Medium): returned permits keep counting as "on file"
- **Where:** `arc/services.py:1802` `permit_gap` and `all_permit_files` (and `with_permit_hints`, `permit_status`).
- **Failure scenario:** A request is approved pending permit and the owner uploads a permit. The committee returns it ("does not match", `return_permit`), then later uses `deny_after_permit`, which gives DENIED. The owner appeals. `permit_gap` counts every file labelled "Township permit", the returned one included, so it returns `[]`. The board sees the badge "Permit on file" and "Permits are on file: you can approve fully.", and `decide_appeal(approved)` passes `_require_permit_on_file`. The project is fully approved on a permit the committee rejected. The same can happen after a send-back: a permit uploaded for the earlier design still counts. `permit_files` (D172 item 7) already ignores files from before the latest return; `permit_gap` does not.
- **Suggested fix:** Apply the same cut-off in `permit_gap` and the list badge: count only files uploaded after the latest `return_permit` event. Consider also any `deny_after_permit` decision. Add a test: return, then deny, then appeal, then approve, which must be refused.
- **Owner decision?** No (it follows D172 item 7).

### ARCP-02 (Medium): permits whose scan did not pass count as on file
- **Where:** `arc/services.py:1767` `all_permit_files` (used by `permit_gap`, `permit_status`) and `with_permit_hints` (Attachment query by label only).
- **Failure scenario:** The scanner is down at upload, so `scan_result=ERROR`. The file is stored and queued (D57). Or a later rescan marks it INFECTED. Or `DOCUMENT_REQUIRE_CLEAN_SCAN` is on and the file is UNSCANNED. `attachments.serve` gives 404 for every one of these (`scan_allows_download`), so no reviewer can open the permit. Yet the page says "Permit on file … you can approve fully", and `decide` allows a full approval. An infected file then becomes the permit of record. `_permit_uploaded` (submit_permit) has the same gap.
- **Suggested fix:** Count a permit as on file only when `scan_allows_download(current_scan(f))` is true. Show files that are still waiting for a scan as "being checked". Add tests for error, infected rescan and unscanned with require-clean.
- **Owner decision?** No.

### ARCP-03 (Medium): the D119 confirm ignores per-kind coverage
- **Where:** `arc/services.py:214` `_permit_uploaded` and `:1874` `decide_permit`.
- **Failure scenario:** A request has two required kinds (Fence, Shed). The committee approves it pending permit. The owner uploads one file tagged "Township permit: Fence" and submits; `permit_files` is not empty, so submission is allowed. A reviewer confirms (`confirm_permit` gives APPROVED). The Shed permit was never on file, but the request is fully approved. That contradicts D172 item 4 ("a request with two required kinds needs both") and "nothing is fully approved without the permit". A deemed approval pending permit leads into the same path.
- **Suggested fix:** In `decide_permit` for `approved`, call `_require_permit_on_file(req, APPROVED, ...)`, or check `permit_gap` against `permit_files` (since the latest return). Optionally make `_permit_uploaded` say which kinds are still missing.
- **Owner decision?** Small. If the owner wants a reviewer's confirmation to be able to accept a permit that covers both kinds but is tagged for only one, give the confirm form a "covers all kinds" tick instead of skipping the check.

### ARCP-04 (Medium): reviewers never see the size the owner gave
- **Where:** `templates/arc/detail.html:60` (`_permit_flag` shows only when the permit is flagged), the CSV export columns in `arc/views.py` (`arc_list`), and the decision letter. `project_sizes` is not rendered anywhere for reviewers (grep shows no template use).
- **Failure scenario:** The shed rule is "over 144 sq ft". The owner types 140 for a 200 sq ft shed. `assess` returns not_needed, so there is no badge, no flag, no gap, and a full approval passes `decide`. The reviewers have no line telling them that the owner stated 140 sq ft, so they cannot check the number against the plans. The D172 requirement then rests on a number no person sees.
- **Suggested fix:** Show "Size given: Shed 140 sq ft (permit needed above 144)" on the reviewer view and in the CSV. Consider stating the size in the decision letter, so the approval covers the stated size.
- **Owner decision?** Whether to print the size in the letter.

### ARCP-05 (Low): the "Required" filter misses requests with no size given
- **Where:** `arc/views.py:339` (`?permit=likely`) and `arc/services.py:2133` `permit_likely_ids`, which tests `.likely` (needed only).
- **Failure scenario:** The badge and the requirement use `required` (needed plus maybe). A request with a size rule and no size given shows "Permit required" in the list, but disappears when the reviewer picks the "Required" filter, and from the filtered CSV.
- **Suggested fix:** Use `permit_summary(...).required`, rename the function and the query value (keep `likely` as an alias), and add a test.

### ARCP-06 (Low): tiny thresholds turn the rule off silently
- **Where:** `arc/services.py:2165` (`parse_size(permit_threshold)`) and `:2191`. The column is `numeric(8,2)`.
- **Failure scenario:** A board member enters 0.001 (the HTML `min=0.01` is client-side only). `parse_size` accepts it and Postgres rounds it to 0.00. On reload, `permit_threshold` is falsy, so `rule_sentence` gives "", `assess` gives None, and the form drops the size field. "Needed above a size" then acts as "no rule": no permit is ever required, and the settings page still shows "Permit: above 0 sq ft".
- **Suggested fix:** Quantize to 0.01 in `save_project_type` and refuse anything below 0.01. Refuse more than 2 decimal places, so 999998.999 does not round either.

### ARCP-07 (Low, owner decision): one board member can change a rule mid-review, their own request included
- **Where:** `arc/services.py:2148` `save_project_type` (`arc.configure` = BOARD). The audit metadata is `permit_rule` only.
- **Failure scenario:** A board member whose own home has a Shed request in review changes Shed to "Not needed", or raises the threshold. The rule applies at once (D172 item 1), so the committee can now fully approve without a permit. `core/conflicts.py` (D65) is not consulted. It is one person, with no second board member and no board notice. The audit says only `above_size`, so a threshold change from 144 to 100000 cannot be told apart from no change.
- **Suggested fix (needs the owner):** (a) Record the old and new rule, threshold and unit in the audit metadata (codes and numbers, not personal data). (b) Tell the board when a permit rule changes. (c) Refuse, or ask for a second board member, when the editor has an open ARC request of that kind (own matter, D65). The other choice is to freeze the rule per request at submission.
- **Owner decision?** Yes: this changes a governance rule.

### ARCP-08 (Low): the settings wording contradicts D172
- **Where:** `templates/arc/project_types.html:8`: "Owners are told when a permit is likely, and reviewers see the same hint, but nobody is bound by it: the committee still decides."
- **Failure scenario:** Since D172 the rule is a requirement that blocks full approval. A board member setting rules is told the opposite.
- **Suggested fix:** "Where a permit is needed, the committee can give full approval only with the permit on file; until then it can approve pending the permit." Also update the stale "hint" docstrings and comments (`permit_summary`, the `arc_list` comment).

### ARCP-09 (Low, owner decision): no way to give a size after submission
- **Where:** `EDITABLE_FIELDS` is limited to draft and changes requested. `_permit_flag` tells the owner "Give the size of: …", but there is no form to do so.
- **Failure scenario:** The board adds a size rule while a request is in review. The size counts as missing, so a permit is required. The owner is told to give the size but cannot: the only ways out are uploading a permit (perhaps not needed), a send-back, or an approval pending permit.
- **Suggested fix:** Either word the owner text for the states where the size cannot be given ("The committee may ask you for the size"), or let the owner add a size with a revision record in open states. Reviewers then see it (ARCP-04).
- **Owner decision?** Yes (who may change sizes after submission).

### ARCP-10 (Info): the service accepts tiny sizes
- **Where:** `arc/permits.py:50` and `arc/services.py:833`.
- **Detail:** `parse_size("1e-100000")` is positive and finite, so it is accepted. `show_number` then writes about 100,000 characters into `project_sizes`. `ProjectForm` (decimal_places=2, min 0.01) blocks this on the web form, so it matters only for future callers such as paper forms or an API. Negative, zero, NaN, infinite, huge and non-numeric values, and unknown kinds, are refused or dropped correctly. Units come only from the board's rule, never from the owner, so they cannot be tampered with.
- **Suggested fix:** Quantize the size to 0.01 and refuse anything below 0.01 in `parse_size`.

### ARCP-11 (Info): audit
- `arc.project_type_saved` gains `permit_rule` (a code), and the uploads are audited as `attachment.added` (owner_type, scan). Ids only, which is fine for privacy. There is no ARC-level event saying a permit was uploaded or which kind it covers. Consider `arc.permit_uploaded` with `{kind_tagged: bool, files: n}`.

## Checked and found sound
- **Vote, appeal and meeting paths:** `_require_permit_on_file` runs on every vote inside the locked transaction, the final applying vote included. `refer_if_short` leads to board votes through the same `_vote`. Appeals allow only APPROVED, APPROVED_WITH_CONDITIONS or DENIED, and the full approvals are checked. `DECISION_ACTIONS` blocks the generic transition endpoint.
- **Deemed approval:** it becomes `approve_pending_permit` with conditions naming the kinds. `appeal_due_on` stays empty. A concurrent upload can only make the outcome stricter. (Caveat: ARCP-01 and ARCP-02 affect `permit_gap` here too.)
- **Uploads:** for a tenant, a former owner (`roles_for(...).owned_lot_ids`), staff or another home, `arc_permit` returns 404 before the service runs. The service re-checks `arc.submit`, `owns_lot` and the open state under `select_for_update`. Closed and final states are refused. The kind tag is checked against `req.type_names`. Files go through `check_upload`, the scan (infected files are refused), private storage and the per-object cap. Attachments are append-only, so a permit cannot be removed after a vote.
- **Label spoofing:** `check_plain_label` (strip, case-insensitive prefix) covers `add_owner_files` and intake `arc_attach`. The counters match case-sensitively on the exact prefix, so look-alike labels never count. No other code path attaches to `ArcRequest` with a free label (paper copies use `SIGNED_FORM`; the agenda attachment is on `TopicRequest`). An untagged permit covers every kind, which D172 decided on purpose.
- **XSS:** notes, citations, kind names and the badge `title` are autoescaped, with no `|safe`. `data-type` attributes are quoted and escaped.
- **Scoping:** the list starts from `ArcRequest.objects.for_user`. The permit filter and badge only narrow that queryset, and the CSV is still gated by `arc.view_all` and audited. The `system_access` Attachment query in `with_permit_hints` is limited to the ids already on the page.
- **Migration 0018:** it only adds columns, with constant defaults (no row UPDATE, so the append-only triggers on `ArcRequestRevision` are not fired). It matches the models, and `maskcopy_fields` is updated.
- **D117:** no page, email or help text in the diff names a script or command.
