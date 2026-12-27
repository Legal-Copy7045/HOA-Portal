# Architectural review and neighbor acknowledgments

The Architectural Review Committee (ARC) decides owners' requests to change the outside of their homes. The deadlines and required submittals come from the Declaration and are settings with citations (architecture rule 6).

## Who can do what

| Role | Can |
|---|---|
| Owner on the deed | Draft, submit and follow their own requests (My home → **Home change requests (ARC)**; also listed on **My requests**); answer acknowledgment requests about neighbors' projects (the **Asked of me** tab); upload a township permit; acknowledge an approval (under the description on the request's page); appeal a denial or an approval with conditions. |
| ARC reviewer | Read all requests, check completeness, record a position, **vote on the decision** (`arc.decide`: ARC reviewers only); two matching votes decide; one Send back or pending-permit vote returns it to the owner. |
| Board | Read all requests and intake steps; **decide appeals** (`arc.appeal_decide`: board members who took no part in the decision); decide at a board meeting a request too few reviewers may decide; configure request types and home neighbors. |
| Manager | Read and do intake steps (completeness, sending acknowledgment requests); never decides. |
| Auditor | Read. |

**Recusal.** A reviewer who is the applicant, an owner, account contact or tenant of the home (today or when the request arose), or of an affected or neighboring home or any home the committee or the board put on the acknowledgment list and still asked (added by hand included, owner 2026-12-08), cannot see the deliberations or act on that request (D65, D87). Internal notes are hidden from them. Adding a home you are part of to the affected homes or the acknowledgment list is refused and recorded in the audit log. A home the applicant adds to their own list is asked like any other but recuses nobody, so an applicant cannot choose their reviewers; the applicant may add up to 20 homes and cannot remove one the committee or the board added (owner 2026-12-08). An ARC reviewer's blank paper application is truly blank: only the board and the manager may print the owner's name on it, and on a reviewer's form the neighbors' homes show their addresses only.

## Setting it up

**Where:** the setup wizard's **Architectural review** step (board), and Settings → **ARC request types**, **ARC approval wording** and **Home neighbors** (board, `arc.configure`).

| Setting | Default | Notes |
|---|---|---|
| Days to check an ARC request is complete | none | From the Declaration. |
| Days to decide a complete ARC request | none | The review clock. |
| Request is deemed approved if not decided in time | none | Only if the Declaration says so. |
| Days an applicant has to appeal | none | |
| Days neighbors are asked to respond within | 14 | 1 to 90. |
| First / last reminder to neighbors who have not answered (days before the deadline) | 7 / 2 | 0 for none. By email to neighbors with a login, else a paper reminder on My items. |
| At the deadline, if some neighbors have not answered | proceed | Go to the committee without the missing answers: silent neighbors are recorded as "no response" and the request goes on; Wait for every neighbor's answer: it waits. |
| Committee members who must agree to decide an ARC request | 2 | 1 to 9. Matching votes from members not recused. |
| Board members who must agree to decide an ARC appeal | 2 | 1 to 9. Only board members who took no part in the original decision. |
| When an owner resubmits after changes were requested, the review clock | restarts | restart: a full review period again; continue: the days that were left. |
| Days an owner has to resubmit after changes were requested | 90 | After this the request closes as withdrawn (never denied). |

1. **ARC request types**: the types of project and what each must include (required submittals).
2. **ARC approval wording**: the "About this approval" wording owners acknowledge on every approval. The letter adds its own box asking for the acknowledgment, right under the decision, so the wording need not ask. Owners who have not acknowledged are reminded by email every 3 days, then weekly after 30 days, 12 emails at most. After the last one the approval stays on My items with **Take off the board's list**, and the owner can still acknowledge it.
3. **Home neighbors**: record each home's neighbors once, from the development plan. They are pre-selected on every request. To enter them all at once, **Import home neighbors** (on the Home neighbors page and the Setup guide's Architectural review step) takes a spreadsheet with four columns of lot numbers: `lot`, `left_neighbor`, `right_neighbor`, `also_affected` (several, separated by commas). A blank cell means no neighbor on that side; each row is that home's own neighbors. Get the template (Excel or CSV) or **Download the current neighbors** to edit and upload again (unedited, it changes nothing). The check page lists any problem by row (an unknown lot, a home as its own neighbor, the same home left and right, a home twice, a lot with two rows, something that is not a lot number) and shows homes to set, neighbors to add and unchanged. Where a home already has a neighbor on a side and the file differs, both are shown, starting at **Keep the portal's (recommended)**; **Use the file's** changes it. Requests already started keep the neighbors they were sent to; the new neighbors apply to new requests.
4. Optional: the Gemini key on Keys and connections, so scanned acknowledgment forms are read automatically ([sysadmin-setup.md](sysadmin-setup.md#56-gemini-the-key-and-the-ai-model)). A board member first confirms on Outside service costs that the key is on a paid Google plan.
5. The paper alteration form's return address and conditions: wizard step 1, Community details.

## The stages

Draft → Neighbor acknowledgments → Submitted → In review (→ Changes requested → In review again, if sent back) → Decided (approved, approved with conditions, approved pending a township permit, or denied) → Appeal (if any) → Completed. The stage strip on the request's page shows where it is and whose step is next (D99).

### 1. Draft (owner)

My home → **Home change requests (ARC)** → **Start a home change request**: the type of project, the description and the required files (each upload is checked and scanned; PDFs and photos, iPhone HEIC photos included: a HEIC photo is kept as a JPEG). Owners can edit a draft. While the request is a draft, the owner can **Remove** a plan or photo uploaded by mistake (Plans and photos). The file is kept on record ("Removed from the draft") but is no longer shown to anyone or sent with the request; if the neighbors had already acknowledged the plans, they are asked again. After the draft is sent on, files can only be added.

If an upload is refused (a file type that is not accepted, a file that fails the scan, too many files), the error shows beside the upload you used (Plans and photos, Township permits, a signed paper form) as well as at the top of the page, and the page opens there.

### 2. Neighbor acknowledgments (D22)

The owner's **Send to my neighbors** button (**Request neighbor acknowledgments** in the history) moves the draft on and emails each neighbor a review link. Plan neighbors are locked on; the board can remove one; the applicant, board or manager can add other homes (the applicant up to 20). A home added after the neighbors were asked is asked at once (emailed, or counted as asked on the paper form); it is never left "not asked yet".

Every neighbor gets the same email, however they were added: who is asking (the ARC) and why them (their neighbor's planned change, next door or nearby), what to do (read the description and plans, say whether they have concerns, comment if they like), that their view informs the committee and the committee decides, the date to respond by (and what happens without an answer), a **Review the plans and respond** button (the quickest way), and that a paper form is available. Reminders before the deadline use the same email.

The card's actions are one row: **Send by email** (emails the waiting neighbors with a portal login their review link; it reads "Send a reminder by email" once everyone has been asked), **Send by paper mail** with the mail class (board or manager: mails the paper form to each waiting neighbor's home through Paper mail and counts them as asked), and **Print a paper form**.

**What the paper form brings.** The form you print is followed by the plans and photos uploaded with the request, the same ones a neighbor sees online: a PDF page by page, each photo on its own page, each page labeled with the form's reference, "Attachment 1 of 3" and the file's name. The same file uploaded twice is printed once. A file that can't be printed (a Word file, a locked or damaged PDF, or anything past 40 pages in all or 20 for one PDF) is named on the form with the reason. Township permits, signed forms and files taken off the draft are never printed. Only the form's own pages, numbered at the foot, need to be signed, scanned and sent back; if someone sends every page, the form is still matched to its request. To save paper, use **print the form without them** under the buttons. **Send by paper mail** always sends the form alone, so it fits one ordinary envelope; it tells the neighbor to see the plans in the portal or ask the association.

- Neighbors with a login answer in the portal (**Asked of me**; the link needs sign-in).
- Everyone else uses the **printable form**: printed, signed on paper, scanned and uploaded. Once a board member has confirmed the paid Google plan, the scan is read and a person confirms it.
- **A form that arrives by email** shows the person checking it who sent it: **Sent in by the requester** (any owner of the requesting home), **Sent in by a homeowner** (named, with their home and whether they are on the request's list of neighbors) or **Sent in from an unknown email address** (also when the mail server could not confirm the sender). Each is a fine way to send a form in; the note says what to look at, such as whether the name and signature match the neighbor. A person still checks every form.
- Each acknowledgment records the capacity, for example "Owner of 12 Fictional Meadow Lane" (D142).
- Reminders go out before the deadline, only to neighbors who have not answered and only while the request is undecided: once it is approved, denied or withdrawn, nobody is reminded. At the deadline the request proceeds (silent neighbors marked "No response after N reminders") or waits, as the rule says. A late answer is still recorded and shown as late.
- **An acknowledgment never decides a request.** It tells the committee what the neighbors said.
- **An objection stands out.** The neighbor comes first on the card with a red **Objects** label and what they wrote under it, and the corner counts "1 objection". An objection written on a signed paper form shows as **Objection on the paper form**; it is still recorded only as acknowledged on paper, and stops counting once an owner of that home answers in the portal after it, or signs a new form after the neighbors are asked again. Until the request is decided, reviewers who are not recused also see a notice at the top of the request with a link to the objection, a mark on the ARC review queue, and "1 neighbor objection" beside "Your vote is needed" in My items. The board packet says how many neighbors object. The applicant sees the label and the start of the comment on the card, and their email that the answers are in says that a neighbor objects.

When no acknowledgment is waiting, the request moves to the committee by itself.

### 3. Submitted and completeness check (ARC reviewer, board or manager)

"The committee: check it is complete" within `arc.completeness_days`: **Complete: start review**, or **Return as incomplete** (it goes back to the owner).

### 4. In review (ARC reviewers)

The review clock runs (`arc.review_days`). Each reviewer who is not recused records a **position** with a comment. Owners never see positions.

**Who decides.** ARC reviewers who are not recused. Board members are not ARC reviewers unless the board appoints them to the committee: they see "The decision so far" (read only) and vote only on a request referred to a board meeting (below) or on an appeal. The panel lists **Who can vote**, whether each has voted, who cannot and why (the applicant, owns or lives at the home, a neighboring or affected home), and a **Remind** button beside each one who has not (board, ARC reviewers and the manager; an email with a link, at most once a day per person; never to or from a recused person; recorded). Each person who may vote has "Your vote is needed" in My items until they vote.

### 5. Decision

Each reviewer not recused **votes**: Approve, Approve with conditions (state them), **Approve pending township permit** (D119: its own box, "Township permit(s) the owner must still upload", appears with that choice and says which permits are on file; left blank it asks for the permits the board's rules still need, and a required permit already on file is never asked for again: approve outright instead), Deny (give reasons), or **Send back for changes** (comments required). **Reasons or comments** go to the owner with the decision they agree with, an approval too (the reasons of a vote that went the other way are not in the letter), and can't be changed once it is decided; remarks for the other reviewers only go in the private opinion or an internal note under Messages. Votes read in words ("Approve pending township permit", not codes). A Send back or Approve pending township permit vote returns the request to the owner at once when as many members agree as the rule asks for (0.108, `arc.return_votes_required`, default 1). When another reviewer has voted Deny, a rule of its own decides what happens (`arc.deny_and_return`, default wait). Every other decision takes effect when `arc.approvals_required` (default 2) members vote the same way; the vote that reaches that number decides. If they disagree, the request waits for another reviewer. Nobody votes on their own home, a neighboring or affected home, or a matter they are recused from; such a vote is refused and recorded. The page shows reviewers "1 of 2 agreed" and who voted; owners never see the votes.

A denial cites the governing section it rests on (for example "Declaration Article VI"); an approval needs none (owner 2026-12-09), and uses the review-days rule's citation when it has one. The portal generates a one-page **decision letter PDF** citing it, signed by the committee and naming no reviewer (owner 2026-12-12), and emails it as an official notice. **Send by email** and **Send by paper mail** sit beside the **Letter** of the latest decision on the Decisions card (0.108; earlier letters keep only their download, and **About this approval** keeps Letter): reviewers, the board and the manager can mail it; a reviewer's letter goes straight to the print-and-mail service once it is set up (otherwise the board or manager mails it); the request shows "Delivered / Bounced / Pending" per decision to reviewers who are not recused.

**Too few reviewers.** If fewer reviewers may decide than the rule asks for (the others are recused), the board is first asked to **appoint another reviewer**: My items shows "ARC request #N needs another reviewer (1 of 2 eligible)" with a link to People and the day it would go to the board. Votes already cast count. Only if it is still short `arc.refer_days_before_deadline` business days (default 5, with a citation) before the review deadline does the request go on the **next board meeting's agenda** (once; never on the day the review starts). Appointing a reviewer, or one no longer being recused, before then cancels that. For a very small committee the board may set `arc.approvals_required` to 1: one member then decides alone (the setting warns about this). An appeal short of board members goes to the board meeting at once. The committee members not recused keep their vote and vote as usual, with no minutes reference (owner 2026-12-09); the board members not recused join them and vote at the meeting on the request's page, giving the minutes or resolution reference (only they see that field). As many must agree as the rule asks for, up to the number who may vote. A vote that is refused (for example a board vote without the minutes reference) changes nothing: no vote, no referral, no agenda item.

**Send back for changes.** When the reviewers agree to send it back, the owner is emailed, the state becomes **Changes requested** and the review clock pauses. The owner revises the same request (every earlier version is kept), may add files, and presses **Send it again**. The clock then restarts with a full review period, or continues with the days that were left (`arc.clock_on_resubmission`). Neighbors are asked again only if a reviewer checked "Ask the neighbors again after the owner's changes". Sending back is not a decision and cannot be appealed. A request not sent again within `arc.resubmit_days` (90) closes as withdrawn.

**Deemed approval.** If `arc.deemed_approval` is on and a request in review is not decided in time, the daily job approves it as deemed, with a letter. A request sent back for changes is never deemed approved while it waits for the owner (the clock is paused), and the permit stages are never deemed approved. If the owner has uploaded a township permit, the approval waits at **Check the permit** until one committee member has looked at it. **When the home is sold** while a request is still open (a draft, waiting on neighbors, in review, sent back, or waiting on a township permit), the portal closes it as withdrawn by itself, with the sale date in the history, and tells the committee in one email: nothing to do. A request is never deemed approved for someone who no longer owns the home, and the new owner starts their own request. A decided request stays decided. So that it does not happen by accident, everyone who may vote gets an email when a review starts, and again 10 and 3 days before the deadline while they have not voted; the reviewers and the board are told when a request was approved this way.

### 6. Township permit (D119)

Approve pending township permit is not an approval (0.108): no decision or letter. The request shows **Pending Homeowner Update: township permit**, and the owner is emailed "Township permit needed" with the permits named. The owner's page offers only the upload ("Township permit", scanned) and the blue **Submit all Permits** inside the permit box. **One** committee member then checks it: **confirm** (no citation needed; full approval and letter, then "Approved pending Homeowner Acknowledgment" until the owner acknowledges), **return** it with comments for the owner (back to waiting for the permit; the flow's Permit check shows no check mark), or deny (with its citation).

### 7. Appeal (board)

A denial's letter and email say **Do not start this work. It has not been approved.** and give the appeal deadline and steps (0.183). The email goes to the applicant and to the other owners of the home who chose notices by email, and one reminder follows a week before the deadline (not when the whole appeal period is a week or less). The owner appeals in the **If you disagree** section at the top of the request, answering **Why are you appealing?** (required). The board members who may decide it are emailed and asked in My items, and read the reason in **The owner's appeal** at the top of the request. A request can be appealed once: the board's decision on the appeal is final, and its letter and email say so. With no `arc.appeal_days` set, an owner may appeal at any time and the letter and email name no deadline.

Within `arc.appeal_days` the applicant may appeal a **denial** or an **approval with conditions** (owner 2026-12-12). A plain approval (by the committee, deemed, or the full approval after the permit) has nothing to appeal: no appeal date, button, letter paragraph or email line. As many **board members** as the rule asks for (`arc.appeal_approvals_required`), who took no part in the original decision and are not recused, must agree; the applicant never decides their own appeal. If too few board members may decide, it goes on the next board meeting's agenda. The appeal letter is signed by the board and names no one.

### 8. Completed

The owner marks the project complete once the work is done (**Mark my project complete**; the tracker reads "The owner: mark it complete once the work is done"). The committee may still **Mark project complete** (0.108); an approval with conditions first waits until the last day to appeal them, when there is one. Until it is, the owner is reminded by email from the day after the planned completion date (or 3 months after the approval when none was given), then every 3 months; 18 months after the approval it is marked complete by itself.

## Records

Every version of every submitted document is kept. Decisions, votes, positions and acknowledgments are append-only. Owners see only requests from their own ownership era of a home. The request's page links its full history (D110).
