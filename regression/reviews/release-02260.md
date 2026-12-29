# Security review: release 0.226.0 (`main...claude/project-thread-ycx5q5`)

One path for the association's letters: write or upload, sign, then mail, email or only file (D-ONE-PATH); every letter goes to its own home and recipient (D-RIGHT-HOME). Migration documents 0032. New pages for people who may write board letters or send documents for signature; no anonymous page, no dependency changed, no approval added or removed.

Two fresh read-only reviewers (security claims and exposure; logic line by line) read the release's changes on 2026-12-29 (UTC). **Counts, first round:** critical 0, high 2, medium 12, low 10, info 1. All are fixed. The two high ones were new in this release and never shipped: a signing from Signatures could replace the signers the board had agreed for a letter, and two forms that name no recipient could no longer be mailed.

## Fixed

- **Who a page is addressed to:** the first address that is not the association's own decides; the recipient's name in the text ("Re:", "cc:") says nothing. What can't be read waits for a person's tick.
- **What the print service recorded** is compared with what was sent: house number, apartment, direction, street and town, in the post office's spelling. Another recipient cancels the order and is told; a record that can't be read is asked for again and never called another recipient.
- **Forms that name no recipient** (the neighbor form, resale certificates) go behind a page with the name and address.
- **A signing from Signatures** never takes the place of the letter the board agreed, and needs the second board member the Approval rules ask for.
- Own matters are checked and audited when signature places are sent; the copy to send by hand carries its attachment; unreadable or changed files are told, not a server error; past mailings keep the address they went to.

## Second round

Two fresh readers checked the fixes: critical 0, high 0, medium 7, low 6 (some found by both). All are fixed with tests.

- An address the portal can't read whole, standing above the recipient's, is told; an address that ends like the association's own is not taken for it.
- More post office spellings count as the same street (Lake View, Fox Hill Rd, SR 8, RR 2, 21st, half numbers); numbers and apartments in another order never do.
- An address with only a small spelling difference waits for a person's tick instead of being refused.
- A name over 100 characters no longer stops its own letter; only a current board member's signature counts as the second one; a missing file is told on every page.

## Checked

Every way to mail a letter compares the page with the recipient right before sending, and the file with its kept fingerprint. The signed original is never changed; the mailing copy is separate. Uploads go through the usual file checks and the malware scan. A person out of scope gets 404. Audit events carry ids and counts only. A real order at PostGrid was not tried: manual check MAN-1785.
