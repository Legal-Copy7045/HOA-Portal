# Architectural review and neighbor acknowledgements

The Architectural Review Committee (ARC) decides owners' requests to change the outside of their homes. The deadlines and required submittals come from the Declaration and are settings with citations (architecture rule 6).

## Who can do what

| Role | Can |
|---|---|
| Owner on the deed | Draft, submit and follow their own requests (My home → **My ARC requests**); answer acknowledgement requests about neighbors' projects (the **Asked of me** tab); upload a township permit; appeal a decision. |
| ARC reviewer | Read all requests, check completeness, record a position, **decide** (`arc.decide`: ARC reviewers only). |
| Board | Read all requests and intake steps; **decide appeals** (`arc.appeal_decide`); configure request types and home neighbors. |
| Manager | Read and do intake steps (completeness, sending acknowledgement requests); never decides. |
| Auditor | Read. |

**Recusal.** A reviewer who is the applicant, an owner, account contact or tenant of the home (today or when the request arose), or of an affected or neighboring home, cannot see the deliberations or act on that request (D65, D87). Internal notes are hidden from them.

## Setting it up

**Where:** the setup wizard's **Architectural review** step (board), and Settings → **ARC request types** and **Home neighbors** (board, `arc.configure`).

| Setting | Default | Notes |
|---|---|---|
| Days to check an ARC request is complete | none | From the Declaration. |
| Days to decide a complete ARC request | none | The review clock. |
| Request is deemed approved if not decided in time | none | Only if the Declaration says so. |
| Days an applicant has to appeal | none | |
| Accept acknowledgements read from scanned forms without a person checking | No | Off: a board member or the manager confirms each signature Gemini read. |
| Days neighbors are asked to respond within | 14 | 1 to 90. |
| First / last reminder (days before the deadline) | 7 / 2 | 0 for none. By email to neighbors with a login, else a paper reminder on My items. |
| At the deadline, if some neighbors have not answered | proceed | proceed: silent neighbors are recorded as "no response" and the request goes on; wait: it waits for every answer. |

1. **ARC request types**: the kinds of project and what each must include (required submittals).
2. **Home neighbors**: record each home's neighbors once, from the development plan. They are pre-selected on every request.
3. Optional: the Gemini key on Keys and connections, so scanned acknowledgement forms are read automatically ([sysadmin-setup.md](sysadmin-setup.md#76-gemini-the-key-and-the-ai-model)). Use a key on no-training terms before real signed forms are sent.
4. The paper alteration form's return address and conditions: wizard step 1, Community details.

## The stages

Draft → Neighbor acknowledgements → Submitted → In review → Decided (approved, approved with conditions, approved pending a township permit, or denied) → Appeal (if any) → Completed. The stage strip on the request's page shows where it is and whose step is next (D99).

### 1. Draft (owner)

My home → **My ARC requests** → new request: the kind of project, the description and the required files (each upload is checked and scanned). Owners can edit a draft.

### 2. Neighbor acknowledgements (D22)

**Request neighbor acknowledgements** moves the draft on and emails each neighbor a review link. Plan neighbors are locked on; the board can remove one; the applicant, board or manager can add other addresses.

- Neighbors with a login answer in the portal (the link needs sign-in).
- Everyone else uses the **printable form**: printed, signed on paper, scanned and uploaded. With Gemini set, the scan is read and a person confirms it (unless automatic confirmation is on).
- Each acknowledgement records the capacity, for example "Owner of 12 Fictional Meadow Lane" (D142).
- Reminders go out before the deadline. At the deadline the request proceeds (silent neighbors marked "No response after N reminders") or waits, as the rule says. A late answer is still recorded and shown as late.
- **An acknowledgement never decides a request.** It tells the committee what the neighbors said.

When no acknowledgement is waiting, the request moves to the committee by itself.

### 3. Submitted and completeness check (ARC reviewer, board or manager)

"The committee: check it is complete" within `arc.completeness_days`. An incomplete request goes back to the owner.

### 4. In review (ARC reviewers)

The review clock runs (`arc.review_days`). Each reviewer who is not recused records a **position** with a comment. Owners never see positions.

### 5. Decision (ARC reviewer)

Approve, Approve with conditions (state them), **Approve pending permit** (name the township permits, D119), or Deny (give reasons). Every decision cites the governing section (for example "Declaration §9.3"); the default citation is the one on the review-days rule. The portal generates a **decision letter PDF** citing it and emails it as an official notice; the request shows "Delivered / Bounced / Pending" per decision to reviewers who are not recused.

**Deemed approval.** If `arc.deemed_approval` is on and a request in review is not decided in time, the daily job approves it as deemed, with a letter. The permit stages are never deemed approved.

### 6. Township permit (D119)

After "approved pending permit", the owner uploads the permit ("Township permit", scanned) and submits it. Reviewers **confirm** it (full approval and letter), **return** it with reasons, or deny.

### 7. Appeal (board)

Within `arc.appeal_days` the applicant may appeal; the **board** decides the appeal, with a letter.

### 8. Completed

"The committee: mark it complete once the work is done."

## Records

Every version of every submitted document is kept. Decisions, positions and acknowledgements are append-only. Owners see only requests from their own ownership era of a home. The request's page links its full history (D110).
