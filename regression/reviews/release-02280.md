# Security review: release 0.228.0 (`main...claude/project-thread-tx104n`)

A board letter mailed through PostGrid shows where each piece is, and a piece that came back or was not mailed waits on My items until a board member dealt with it (D-LETTER-TRACK). Migration documents 0033 (one new append-only table). No new page, no anonymous page, no dependency changed, no approval added or removed, no new permission.

Two fresh read-only reviewers (security claims and exposure; logic line by line) read the release's changes on 2026-12-29 (UTC). **Counts, first round:** critical 0, high 0, medium 3, low 10 (several found by both). All are fixed.

## Fixed

- Dealing with a piece settles only what the page showed: when it comes back later, My items asks again.
- A status is kept whenever it differs from the last one, so the page always shows the newest; the carrier's own cancellation counts as a letter that did not arrive.
- The link on a returned letter gives the signed copy with its attachment; the list no longer calls a returned letter "Mailed"; a board member the letter is addressed to is told that another member handles it.
- In a masked copy, a letter's two orders still match their tracking. A System status count nothing showed is gone.

## Second and third round

Fresh readers checked the fixes: critical 0, high 0, medium 1 (found by both, a gap in the first fix), low 5. All are fixed with tests: dealing with the same piece a second time is kept; a lost piece that moves again needs nothing; an answer without a status or a late tracking number changes nothing else; the messages say when another piece still waits.

## CodeRabbit and fourth round

CodeRabbit found 3 minor points in the code and docs, all fixed: one answer of PostGrid is stored whole or not at all; the notes say what the list shows and when a lost letter stops asking. A fresh reader then checked the final code: critical 0, high 0, medium 0, low 0, one line in the reference completed.

## Checked

Reading and marking need the same permissions as mailing (`mail.print`, the board only); anyone else gets 404. A letter to oneself is another member's matter. The new table has its append-only trigger. The number of queries on My items is unchanged. Audit events and logs carry ids and counts only. A real certified letter was not followed at PostGrid: manual check MAN-1795.
