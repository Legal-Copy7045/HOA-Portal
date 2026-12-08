# Handback: compact PDFs (D180), branch claude/b085-compact-pdfs

## The owner's requests (2026-12-08)
1. "Check the whitespace on the PDFs. This feels like a lot of top padding, I'd like to keep things compressed so we send as little paper as possible."
2. Relayed by the coordinator: "It looks like Postgrid adds a single address sheet ahead of the content page, so we could tighten it up the same way as the email / download version".
3. Relayed by the coordinator: "make the courier tables space out so they align properly."

## What changed
Only layout, spacing, placement and table alignment changed. No letter sentence was changed, so this should not conflict with claude/b085-friendly-wording. Two pieces of UI help text were reworded: the Paper mail settings help and the extra-page price rule's help.

### 1. Compact house style
This lives in `core/pdf.py` and applies to every generator.
- Content starts 0.45 in from the top (was about 0.85 in) and ends 0.69 in above the foot (was 1.25 in). The footer sits at 0.4 in.
- Side margins are 3/4 in (were 1 in).
- Body text is 10.5 pt on 13.5 pt lines (was 11 on 15). Small print and table rows are 8.5 pt on 10.5–11 pt lines (small print and mono were on 15 pt lines). Gaps are smaller.
- The letterhead is smaller: an 11 mm logo and a 14 pt name (were 14 mm and 15 pt).
- The floors hold, and are tested: body text ≥ 9.5 pt, small print ≥ 7.5 pt, every edge ≥ 0.4 in from the paper's edge.
- Paper mail's placed letters follow the same rules.
- Payment slips go six to a sheet (were three). Receipts lose their blank lines.
- I also fixed the logo's scale rounding: small logos were drawn up to 0.6% too large.

### 2. Layouts chosen by purpose (`pdf.layout(WINDOW|PLAIN)`)
- **Default is WINDOW.** When no layout is set, a letter uses the window layout, so a copy meant for mailing never loses its window address.
- **WINDOW** is for letters the board prints and folds into a #10 window envelope:
  - The address sits exactly at Paper mail's window settings. Every allowed position still renders; the existing tests pass.
  - The date, "CERTIFIED AND REGULAR MAIL", and a statement's account number and home go in a column to the right of the window. When the window is set too far right to leave room, they go below it.
  - The letter starts right under the window, and nothing else shows through it (tested).
- **PLAIN** puts the recipient under the letterhead with the side lines beside it, and the content follows immediately. It is used for:
  - emailed, downloaded and portal copies (a statement not printed for mailing, the after-sale welcome letter, `document_send`'s emailed copy, ARC decision letters' emailed copies);
  - the statement behind a delinquency notice, and every Paper mail enclosure (only the first page ever sits in a window);
  - **a print-and-mail service's copy when it adds its own address sheet, which is now the default** (owner's second message).

### 3. Print-and-mail services
- **Default**: PostGrid gets `insert_blank_page` and Click2Mail gets "Address on Separate Page". Our letter is PLAIN, with no window gap.
- **New Paper mail setting**, "where it prints the address". Choosing **"On the letter's first page"** (not the default) does this:
  - PostGrid gets `top_first_page` and Click2Mail gets "Address on First Page".
  - The window layout leaves their clear zone empty (`CLEAR_ZONE`: 0–4.75 in from the left, 0–3.4 in from the top).
  - The logo, the wrapped association name and the date go to the right of the zone.
- **For the owner's decision**: the first-page option saves one sheet and one extra-page fee per letter ($0.10 at PostGrid's published price; 44 homes → about $4.40 per monthly statement batch, about $53 a year). It also keeps more notices within First-Class's one-ounce step.
- **DocuPost** is not affected: it is sent HTML and lays out its own page.
- **Cost**: `print_mail.price` counts the address sheet only when the service adds one.
- `ProviderMailing.address_on_first_page` is recorded on each service mailing.
- **Migration**: `comms/0045_compact_pdfs`. This is the next free number on main; renumber at integration.

### 4. Double-sided printing
- "Print on both sides" is now on by default. The migration switches it on only where no person ever saved the Paper mail settings row.
- The send form's box is ticked by default and can be unchecked for one mailing.
- `send`, `quote` and `service_send.queue` default to the setting.
- The setting is linked from the setup wizard's "Statements and notices" step and described in the manual.

### 5. Tables on one grid (owner's third message)
- **Helpers**: `pdf.grid`, `pdf.grid_rows` and `pdf.label_values`.
- **The grid**:
  - Every fixed-width table spans the text width: 98 Courier characters, ending at the text's right edge.
  - Columns are 2 spaces apart.
  - Money columns are 12 characters wide and right-aligned, so the amount columns of two tables on one document end at the same x.
  - One description column flexes. Long descriptions wrap within their column.
  - A cell that must stay on one line (the slip's name) is cut at a word and ends with "…". It never runs into the next column.
- **Converted**:
  - the statement ("What this amount is made of", "Paid ahead", "Charges not due yet", "Account activity", the tear-off slip);
  - period statements (totals and activity) and the open-charges table;
  - payment slips, receipts, the paper statements cover list;
  - financial statements, meeting packets, the 1120-H worksheet;
  - the audit export summary, the treasurer handover, the cash-flow forecast, the referral packet.
- Report PDFs (`core/report_pdf.py`) are proportional-font tables and were left alone.

## Vendor research: NOT verified
The build environment could not read the vendors' pages on 2026-12-08:
- PostGrid's create-letter reference returned 404, its guidelines page answered empty, and docs.postgrid.com did not resolve.
- Click2Mail's developer and help pages returned 403.
- DocuPost's openapi.yaml was read: it has no address placement option and no letter clear zone.

The first-page option words and the clear zone come from the code's notes and the envelope geometry, not from the vendors' published templates. Because of that, the first-page option stays off by default and has a manual proof check. Double-sided pricing is still counted per page.

## Measurements (before → after)
Pages come from the real generators, with fictional data, measured before the table-grid change. The new tests guard these counts as "at most". "Mailed" means the window layout plus the prefer-email box; "email" means `mailed=False`.

Sheets are worked out from the pages:
- **Printed here**: before, one side per page (the old default); after, both sides.
- **Service piece**:
  - With the default, the service's address sheet (a sheet of its own) plus our plain letter on both sides.
  - "(first page)" means the opt-in, without the address sheet.
  - A service statement piece is the covering letter plus the plain statement.

| Document | Pages | Sheets, printed here | Sheets, service: default (first page) |
|---|---|---|---|
| Statement, 3 lines, mailed | 2 → 1 | 2 → 1 | 4 → 2 (1) |
| Statement, 3 lines, email/download | 1 → 1 | — | — |
| Statement, 12 lines, mailed | 3 → 2 | 3 → 1 | 5 → 2 (1) |
| Statement, 12 lines, email/download | 2 → 1 | — | — |
| Statement, 30 lines, mailed | 3 → 3 | 3 → 2 | 5 → 3 (2) |
| Statement, 30 lines, email/download | 3 → 2 | — | — |
| Delinquency notice (first or final) + statement | 2 → 2 | 2 → 1 | 3 → 2 (1) |
| Violation notice | 1 → 1 | 1 → 1 | 2 → 2 (1) |
| Welcome letter (mailed / email) | 1 → 1 | 1 → 1 | 2 → 2 (1) |
| Paper mail letter (meeting wording) | 1 → 1 | 1 → 1 | 2 → 2 (1) |
| Payment slips, one home, a year | 4 → 2 | 4 → 2 (owners print these one-sided, for cutting) | — |

Before/after images of a fictional statement (three dues lines and one long description) and a first delinquency notice are in `HANDBACK_compact_pdfs/`:
- `statement_mailed_before-1/-2.png` → `statement_mailed_after-1.png`: 2 pages → 1. The tables were narrow and the long description was cut mid-word; now both tables are on one full-width grid, the description wraps, and the amounts line up.
- `statement_email_*`
- `notice_first_*`

## Tests
- **New**:
  - `core/tests/test_pdf_compact.py` (10 tests): sizes and edges, the window, clear-zone and plain layouts.
  - `comms/tests/test_print_mail_compact.py` (14 tests): vendor defaults and the first-page option, the plain vendor letter, the empty clear zone, the cost estimate, sheets, both sides, settings, the setup wizard.
  - `ledger/tests/test_statement_compact.py` (11 tests): statement pages for 3, 12 and 30 lines; every required element in the text; mailed against plain; cross-owner 404s; column x-positions measured in the PDF for short and long descriptions; slip alignment; ellipsis.
- **Updated**:
  - House-style tests: the date is beside the window, and window checks use mailed copies.
  - The letterhead test is renamed from 14 mm to 11 mm.
  - The test helpers now read the side lines.
- `python3 regression/run.py --stage ci` (final): 14 passed, 0 failed.
- `pytest core comms ledger governance compliance`: 10,313 passed, 6 skipped, 18 failed on the first full run. All 18 were fixed:
  - `address_placement` was not classified in `core/maskcopy_fields.py` (14 maskcopy tests);
  - "untick" in the manual failed the US spelling check;
  - two assertions were written for the old layout: "partly paid" now sits in the description column, and the long Paper mail letter now spills onto page 2 sooner.
  - Those test files were re-run after the fixes: 96 passed.
- `pytest arc community payments accounts operations documents reports`: 4,045 passed.

## Proposals for the owner (not done)
- Make the first-page address placement the default once a test proof confirms the clear zone. It saves a sheet and a page fee per letter.
- A statement sent through a service is a covering letter plus the statement. Letting the statement itself be the letter would save one more page per home. That is a content change.
- Report PDFs shrink wide tables down to 6 pt, below the 7.5 pt small-print floor. That was there before this change and is left as is.
- Persona scenario outputs (claude/b083-persona-suite) were not regenerated on this branch.

IDs and manual checks are proposed in `HANDBACK_compact_pdfs_ids.yaml`.
