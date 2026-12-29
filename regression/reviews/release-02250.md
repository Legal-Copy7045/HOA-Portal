# Security review: release 0.225.0 (`main...claude/project-thread-mq40ed`)

An uploaded or library PDF signed on its own pages gets no certificate page (D-ONE-SHEET-UPLOADS); a signing completed before can get such a copy. Migration documents 0031 (one append-only table). One new action on the signing's page, for people who may send documents for signature. No new page, no dependency changed, no approval added or removed.

Two fresh read-only reviewers (security claims and exposure; logic line by line) read the release's changes on 2026-12-29 (UTC). **Counts, first round:** critical 0, high 0, medium 5, low 9, info 1. All are fixed.

## Fixed

- **SIR-001, SIR-503 (medium):** the first signed PDF counted as a replaced version, so the retention schedule could list it for disposal. It never does now: Verify needs both files.
- **SIR-501 (medium):** a signed copy sent for signing again printed its new code over the old one. It keeps its certificate page.
- **SIR-502 (medium):** the signed PDF could be out of reach while the new copy waited for its malware scan. A copy that can't be opened yet isn't kept, and the first file is served if a later scan refuses the copy.
- **SIR-504 (medium):** the new checks were missing from the scenario matrix and the how-to map.
- **SIR-002, SIR-003, SIR-505 to SIR-512 (low, info):** a long typed name was cut short; a re-saved copy of a document signed twice was matched to the older signing; error words, a leftover file after a failure, and wording of pages, manual checks and docs.

## Second round

Two fresh readers checked the fixes: critical 0, high 0, medium 0, low 7 (some found by both). All are fixed.

- An earlier signed copy after page 20 of a long packet is found too, and the search stops after 10 seconds and then keeps the certificate page.
- That search no longer runs when the signing's page is opened, only when a PDF is made.
- A long typed name whose signature picture can't be read keeps the certificate page, and an open signing's page says beforehand when a name goes there. The manual and the send pages name the exceptions.

## CodeRabbit and third round

CodeRabbit found six points, all fixed: making the copy now waits for a disposal under way (its medium one), a comparison no longer fails when the stored file was disposed of, the page says which file people really get, and wording. Two fresh readers then checked these fixes: low 7 (4 different points). Two are fixed (what a comparison says once the file is gone; the reason given when the certificate page stays); the rest is in #838.

## The line at the foot of signed pages

A print-and-mail service cut the line off, so it stands a little higher (21 pt). Two fresh readers checked that change: low 1, info 2, all cosmetic or wording, in #838.

## Checked

Making the copy needs the same permission as sending for signature and access to that signing; others get 404. The copy is made from the same original and the same signatures, is sealed when a seal certificate is set, and is refused when the first was sealed and no certificate is set now. The first signed file, its record and its events are never changed. Verify answers genuine for both files and still says what differs in a changed one. Audit events carry ids and page counts only.
