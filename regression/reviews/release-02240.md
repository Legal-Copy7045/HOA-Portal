# Security review: release 0.224.0 (`main...claude/project-thread-uf7q2y`)

A PDF can go with a board letter, an announcement and a paper mailing (D-MAIL-ATTACH). Migrations documents 0030 (an append-only table, one column) and comms 0079 (one column). One new page, which opens an attachment. No dependency changed. No new approval.

Two fresh read-only reviewers (security claims and exposure; logic line by line) read the release's changes on 2026-12-28 (UTC). **Counts, first round:** critical 0, high 0, medium 2, low 5, info 0 (three of the low ones were found by both). All are fixed.

## Fixed

- **SIR-501 (medium):** the masked copy for the test system failed once one person had uploaded two attachments whose names mask alike. The checksum now stays distinct.
- **SIR-502 (medium):** the mailing page's price, and what a send authorizes, left out the attachment's pages.
- **SIR-001, SIR-503 (low):** the printed name of an attachment was not part of the wording the board agrees, so the same file under a better name was refused as no change.
- **SIR-002 (low):** an announcement whose attachment can't be read for a moment is emailed later instead of never.
- **SIR-003, SIR-505 (low):** a missing file made an agreed letter's page and an announcement's PDF fail. The letter opens, so the file can be replaced.
- **SIR-004, SIR-504 (low):** a correction draft saved from a second page kept the earlier attachment.
- **SIR-506 (low):** a file name the PDF fonts can't print becomes "Attachment".

## Second round

After 0.223.0 was joined, two fresh readers checked the fixes and the joined code: medium 1, low 2, all fixed.

- **Medium:** the emails of an announcement that is also mailed stopped for good when the attachment could not be read at that moment. They are now tried again on the usual schedule, then go on paper.
- **Low:** a correction draft saved from a second page where nobody chose a file could put the first attachment back. Only a choice made on that page counts now, and the page says which attachment the draft has.
- **Low:** an accent in the attachment's name was dropped from the downloaded file's name.

## Third round

Two fresh readers checked the second round's fixes: medium 1, low 4 (one found by both), all fixed.

- **Medium:** only a missing file was taken as "can't be read"; a file store that is down raises errors of its own. Any fault now counts, so the emails are tried again.
- **Low:** the page now carries the attachment it was opened with, so an untouched second page never undoes a choice, also when it was opened from a draft or the attachment was taken off; the message says when there is none; owners who get paper after the last try are recorded before their letters are made, so a restart never emails them too.

## Checked

Uploads are scanned, laid out again without links, scripts, form fields or files inside, kept private and streamed after a check of who may read what they go with; others get 404. Audit events carry ids and page counts only. Not tried with the real print service (MAN-1783).
