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

## CodeRabbit

CodeRabbit found 16 points (it called 9 of them major), all fixed with tests:

- A street name a letter or two off ("Main", "Maine") is no longer taken for the same one after sending: the order is stopped as not confirmed. Building and apartment numbers keep their meaning, a basement or a half number counts, and an apartment on its own line belongs to the home.
- A former owner's address on a street of the same name in another town is a good address.
- On an uploaded letter, a name over the sender's address is not the recipient's, a "cc:" is no recipient when the association shares the address, and only whole parts of an address are left out of the mailed copy.
- When signature places are sent, the agreed file and the home are checked again. A file the malware scan holds back isn't shown on the letter's page.
- An answer from PostGrid without a recipient is "not confirmed", not "another recipient". A typed name that runs into the next signature keeps the certificate page (from 0.225.0). Two sentences in the manual.

## Third round

Two fresh readers checked those fixes: critical 0, high 0, medium 6, low 3 (some found by both). All are fixed with tests: a sold home is recognized again when its town, ZIP code, a phone number or "Lot 7" stands on a line of its own; the post office's whole list of street types is known, so a right letter isn't stopped for its spelling; a floor and an apartment together, "PA-52", and streets named after a saint or a mount are read right; two addresses in the letterhead no longer hide the recipient's name.

## Fourth round

Two fresh readers checked the last small changes: critical 0, high 0, medium 2, low 5, and one earlier low point fixed only in part. All are fixed with tests: "12 Pine" and "12 PINE ST", and "Route 52A" and "STATE ROUTE 52A", are the same street again, so a right letter isn't canceled for its spelling; "Washington" is not confirmed as "Fort Washington"; homes known by a lot number, a floor on a line of its own and an address typed all on one line are compared in full; a letterhead address with "|" between its parts needs no address page.

## Checked

Every way to mail a letter compares the page with the recipient right before sending, and the file with its kept fingerprint. The signed original is never changed; the mailing copy is separate. Uploads go through the usual file checks and the malware scan. A person out of scope gets 404. Audit events carry ids and counts only. A real order at PostGrid was not tried: manual check MAN-1785.
