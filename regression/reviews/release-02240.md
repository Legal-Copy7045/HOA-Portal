# Security review: release 0.224.0 (`main...claude/project-thread-uf7q2y`)

A PDF can go with a board letter, an announcement and a paper mailing (D-MAIL-ATTACH). Migrations documents 0030 (an append-only table, one column) and comms 0079 (one column). One new page, which opens an attachment. No dependency changed. No new approval.

Two fresh read-only reviewers (security claims and exposure; logic line by line) read the release's changes on 2026-12-28 (UTC). **Counts:** critical 0, high 0, medium 2, low 5, info 0 (three of the low ones were found by both). All are fixed.

## Fixed

- **SIR-501 (medium):** the masked copy for the test system failed once one person had uploaded two attachments whose names mask alike. The checksum now stays distinct.
- **SIR-502 (medium):** the mailing page's price, and what a send authorizes, left out the attachment's pages.
- **SIR-001, SIR-503 (low):** the printed name of an attachment was not part of the wording the board agrees, so the same file under a better name was refused as no change.
- **SIR-002 (low):** an announcement whose attachment can't be read for a moment is emailed later instead of never.
- **SIR-003, SIR-505 (low):** a missing file made an agreed letter's page and an announcement's PDF fail. The letter opens, so the file can be replaced.
- **SIR-004, SIR-504 (low):** a correction draft saved from a second page kept the earlier attachment.
- **SIR-506 (low):** a file name the PDF fonts can't print becomes "Attachment".

## Checked

Uploads are scanned, laid out again without links, scripts, form fields or files inside, kept private and streamed after a check of who may read what they go with; others get 404. Audit events carry ids and page counts only. Not tried with the real print service (MAN-1783).
