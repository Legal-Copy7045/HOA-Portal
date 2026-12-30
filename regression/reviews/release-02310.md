# Security review: release 0.231.0 (`main...claude/project-thread-2ufg2t`)

Signed PDFs leave out the Signing Details sheet by themselves: a daily job files a copy of older signings without it, and the sheet is a download of its own. The sign-in page asks the browser for a saved passkey as it opens. No migration, no new anonymous page, no dependency changed.

Three fresh read-only reviewers (bugs, claims, exposure) read the release on 2026-12-30 (UTC), after three rounds of the stand-in review. **Counts:** critical 0, high 0, medium 1, low 4, info 3. A last look at the fixes found one info point.

## Fixed

- **Approved minutes:** when a meeting's approved minutes are a signed PDF, the portal's own copy keeps the approval. Before the fix they would have read as a draft again, and certified copies would have been refused.
- **Packets:** an owner's ZIP of a packet made before the copy still holds the document.
- **Public Verify:** minutes of an executive session tell no title or signer when the meeting holds the signed file instead of the draft, and keep their sheet.

## Accepted or left for later (issue 838)

- A letter mailed or emailed by hand and marked later can get its copy in between; both files verify.
- The record of a copy names the signing's sender as its maker; the audit log names the portal. No page shows it.
- An agreed letter whose PDF is itself a signed library document is refused after the copy; uploading the PDF on the letter works.
- One claim's wording: the 72 hour wait for a moved payment account is the starting value, not a floor.
- The hold after a restore delays the copy. A letter sent after the backup and unknown to the restored records can still get one later; the first file stays.

## Checked

52 of 53 claims held; the other is the wording above. bandit and pip-audit found nothing. The passkey request names no login and no key, adds no route and uses the existing check. The sheet's download is limited to the board and the signing's own signers.
