# UI review: the checklist before the owner sees a screen (0.110)

Owner 2026-12-14: "I keep finding little UI issues, such as buttons too close to the sections ...
How do we get to a place where these UI elements don't keep reoccurring, or that I don't have to
keep finding them and reporting them?"

Three layers, in this order. A screenshot goes to the owner only after all three, and only for a
meaningful visual change, with or after the merge, never holding a release (owner 2026-12-16;
`development.md`, "Function first, polish after").

1. **Shared styles only** (`core/tests/test_layout_one_offs.py`). Button rows (`.form-actions`,
   `.actions`), forms (`.field`, `.form-grid`, `.stack`), cards, panels, lists, grids and page
   width come from the design system at the top of `static/css/site.css`. The page-specific part
   below its marker may not gain spacing or layout declarations (a frozen count that only goes
   down), and no template sets layout in a `style` attribute (emails excepted).
2. **The walk's layout rules** (`regression/layout_rules.js`, `regression/walk_rules.js`), each
   learned from a report of the owner's (`regression/tests/test_reported_layouts.py`). The
   walkthrough runs them on every page type for every role, desktop and phone, up to three
   records of each type in different states (`WALK_SAMPLES`), and on every page each
   multi-person flow lands on after every step (the states the seed alone never shows). A
   failure is a low finding (D-WALK-LOWS, 0.120.2): it fails its check and is listed (the
   pages on the nightly walk's morning list, a pull request's flows on its run), but never stops
   the release; the next release fixes it. A pull request's walk crawls no pages, so check your
   own changed pages before screenshots (`WALK_CRAWL=on` with `WALK_SCOPE_BASE` crawls them).
3. **This checklist**, read against every changed page before screenshots are taken. Note in the
   PR which items were checked; a "no" is fixed first, or raised with the owner as a question.

## Checklist

Layout (the rules catch most of these; look anyway)
- Buttons keep at least 16 px above the next section; a heading keeps 12 px under the box above.
- Fields side by side line up their boxes even when a label wraps; labels in one form all sit above.
- Tables compared on one page (months, years) put their columns at the same places.
- No squeezed column: a name never breaks letter by letter; a table cell is never a tall thin strip.
- A tinted strip keeps its card's padding on both sides or fills it edge to edge; status is a chip
  or tone inside the card, the same on every waiting strip, in light and dark.
- A section that opens is a panel (`details.panel`, + box) or a folding card (`details.card.collapsible`); small folds show the shared arrow. Never a plain `details.card`.
- Buttons side by side keep a gap (at least 6 px; the shared `.actions` row gives 8 px).
- Buttons for one thing form one tidy row (or one column on a phone), equal heights; the main
  action is the filled blue button, once.
- No big empty gap beside a short column; one page width; menu items on one line.
- No two tiles, links or buttons on one overview open the same page.

Words and content
- No program names on screen (`approved_pending_permit`); sentence case ("You", not "you").
- Each action offered once per page (Pay now: once).
- No "What this page is for" boxes; at most a small link to the guide.
- Money shows thousands separators (1,000,000), also while typing.
- One name for one thing across pages (What to bring / Also bringing; Documents related to my property).
- Email and paper mail are unmistakable: their own icon and their own word.
- What matters now comes first (a live meeting's Join is the top of the Dashboard).
- Actions come first (owner 2026-12-18): a section where someone must act (Needs the board, waiting
  for a second board member, to decide, to record) is the page's first section, above setup, history
  and lists (`core/tests/test_actions_first.py`; a page where it rightly sits lower is listed in
  `ALLOWED` with the reason).
- Inputs accept what people naturally type (free-text citations); requirements that are advice
  are shown as advice, not as blocks.

States and sizes
- Real-looking data: empty, one, many; long names and addresses; overdue, processing, credit;
  recused; past and future; every step of a workflow (draft, waiting, returned, decided).
- Desktop (1280 and wide) and phone (390), light and dark.

## A new report from the owner

1. Rebuild it as a case in `regression/tests/test_reported_layouts.py` (date, what he saw, the
   markup as it was, the fixed markup).
2. If no rule catches it, add or sharpen one in `regression/layout_rules.js` until the case is
   caught and the fix is clean.
3. Add a line to the checklist above when it is not a layout rule (wording, order, behaviour).
4. Then fix the page, and let the walk find any other page with the same fault.
