# 0.86.0 UI wording: handback

Branch `claude/b086-ui-wording` (from `origin/claude/integ-0860` b3d9b5d). No migrations. VERSION, CHANGELOG.md, regression/ids/*, regression/manual.yaml and RUNS.md are untouched.

## Proposed changelog lines
- The home page card "Changes requested by the owners": Approve, the reason box and Decline sit on one aligned row with equal buttons; an owner's reason shows once, on the "Asked" line. The same row is used on the capital-contribution, payment-plan, write-off, reimbursement, Stripe-difference and reversal cards.
- "Kind" is "Type" everywhere a person reads it (labels, headings, filters, table columns, emails, PDFs, the owner manual and glossary): "Project type", "Work type", "Item type", "Policy type", "Answer type", "Request type", "each type of document". Stored values and URLs are unchanged. A test now fails if "kind" comes back in display text.
- Server tasks: "Start…" is "Set up" and "Start" is "Run", both the same size; "Back up now…", "Restart…", "Open…" and "Key and test…" lose the ellipsis.
- Long choices (the homes to ask, the "How to mail it" choice on a collections case) fill their field and never widen the page; date and month fields are 44 px tall with an easy picker button on touch screens.

## Proposed manual checks (MAN-720..723; add to regression/manual.yaml)
- MAN-720 approve and decline cards: on a phone and a desktop, open the home page card and the five detail cards listed below; Approve, the reason box and Decline share one row (wrapping on a phone), buttons the same size, bottoms aligned.
- MAN-721 Server tasks: "Set up" (opens a page) and "Run" (runs after one confirm) are the same size and line up.
- MAN-722 Walk the owner, board and sysadmin pages, an email and a letter PDF: no "kind" in text a person reads.
- MAN-723 Collections case on a phone: the "How to mail it" choice stays inside the card.
- manual.yaml line ~218 (and any check) names the button "Back up now…": it is now "Back up now" (docs/manual and the test are updated; manual.yaml needs the same edit).

## 1. UI standards pass (docs/reviews/ui-standards-2026-12-07.md, read from origin/claude/festive-carson-c60uuq; it is not on integ-0860)
Done: Server tasks buttons (addendum); R-9 long select (all selects: max-width, min-width 0, ellipsis; selects in form grids fill the field); collections mailing-method selector (page priority 2); 44 px date/month fields and a larger picker target on touch (page priority 4, Resolutions); same-size, aligned approve/decline cards (section 4/6).
Left, with reason: page priorities 1 (calendar), 3 (mobile header), 5 (homeowner dashboard) and 6 (navigation spacing) and sections 1, 2, 7-11 as general checks: no defect was demonstrated without a browser walk (the walkthrough does that and this release must not redesign); earlier phone passes (0.71-0.72) already cover calendar cards and the header. Nothing in them was changed.

## 2. Approve/decline cards (new CSS class `.decide-row`, static/css/site.css)
Fixed: community/_accounts.html (home page card; reason shown once: removed the `: reason` from community/_change_subject.html), ledger/capital_contribution_detail, ledger/payment_plan_detail, ledger/writeoff_detail, operations/reimbursement_detail, payments/board (Stripe differences), ledger/lot (reversals waiting).
Checked, already fine (two plain buttons, same size, no label above): comms/inbox, community/person_merge_proposal, accounts/suspended_logins, governance/committee_manage, ledger/books/close (one inline form), others use a single-form button pair.

## 3. kind -> type sweep
Rewritten (display text only, ~80 files): Python labels, help and error text, templates, emails, PDFs, docs/manual, docs/glossary. Kept on purpose, marked `# us-english: keep`: SQL column names (analytics/recorder.py), AI prompt format (core/ai.py), the import CSV column named `kind` (ledger/historic), log/code errors naming an argument, an element id, and two model `help_text` strings in arc/models.py (changing them needs a migration: change them in the next release that has one). The check (`regression/tools/us_english.py` `STIFF_WORDS`, `core/tests/test_us_english.py`) reports "kind"/"kinds" in display text; it never rewrites them; a comment-only line just above a literal also marks it.
Other stiff words met: none rewritten; "Kind" columns became "Type".
