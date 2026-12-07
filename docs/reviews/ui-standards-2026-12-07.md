# HOA Portal: UI standards and refinement rules (owner, 2026-12-07)

Queued for a future release (after the 0.81.0-0.83.0 work), as given by the owner. It is a refinement pass under these rules: no redesign, no new features, no change to business logic. The full rules follow.

## Scope
- Apply consistently across the homeowner, board, administrator and other role views.
- Preserve the design language, branding, workflows and functionality.

## Sections
1. **Responsive layout**
   - No page-level horizontal scroll at 320, 360, 375, 390 and 430 px, tablet or desktop widths.
   - `min-width: 0` on flex and grid children.
   - Long names, email addresses, street addresses and reference numbers wrap or truncate.
   - Tables get an intentional mobile form: stacked, or a contained scroll region.
   - Forms, cards, dialogs and action groups adapt to the width.
   - No fixed heights.
2. **Mobile navigation and header**
   - A compact header: the menu control, brand, association name and mode switch never crowd each other, and the name wraps or truncates.
   - The mode switch keeps working.
   - Clear expandable sections, with consistent active, expanded and collapsed states.
   - The drawer is usable on small screens.
3. **Touch targets and accessibility**
   - Targets of about 44×44 px, including calendar navigation, dropdown triggers and pagination.
   - Visible focus; accessible names on icon-only buttons.
   - Sufficient contrast, and status never shown by color alone.
   - Labels tied to their fields; validation errors easy to find.
4. **Cards, panels and spacing**
   - Consistent padding, borders, corner radius and spacing.
   - A clear hierarchy, neither excessive whitespace nor cramped density.
   - Related items grouped.
   - Primary actions prominent; secondary and destructive actions distinguishable.
   - Cards aligned.
5. **Forms**
   - Full-width controls; selects, date fields and long option labels never overflow.
   - A single column on mobile.
   - Consistent labels, logical groups, errors beside their field.
   - Entered values kept on error; required fields clear.
   - Controls never compressed.
6. **Buttons**
   - A consistent hierarchy: primary, secondary, tertiary, destructive.
   - Consistent heights, padding and type.
   - Groups wrap or stack on narrow screens.
   - Destructive actions set apart from primary ones.
   - Clear labels; visible disabled, loading and done states.
   - No change in behavior.
7. **Tables**
   - Readable, with numbers aligned.
   - Consistent dates, currency and statuses.
   - Long values never blow up columns.
   - Row actions reachable on mobile.
   - Clear empty states; no information lost on mobile; text never too small.
8. **Statuses and notifications**
   - One badge standard, with consistent colors and labels.
   - Strong colors only for meaningful states (overdue, rejected, failed, urgent); neutral styling for metadata.
   - Distinct success, warning, error and info messages, dismissible where it fits.
   - No overuse.
9. **Calendar**
   - Cards fit on mobile, and titles and descriptions wrap.
   - Dates and key details easy to scan.
   - Information kept separate from actions; RSVP and cancel reachable without overflow.
   - 44 px month and date navigation.
   - Long names never stretch the layout.
10. **Dialogs**
    - Fit the viewport, scrolling inside the dialog.
    - Actions visible; no nested scrolling.
    - Expected dismiss behavior, including the keyboard.
    - Never hide confirmations or errors.
11. **Typography**
    - Keep the brand and palette.
    - Consistent sizes and weights for titles, headings, labels, body, metadata and helper text.
    - Comfortable line length; consistent icons.
    - No decoration for its own sake.
12. **Page priorities**
    1. Calendar: mobile card overflow, description wrapping, action placement.
    2. Collections case details: the mailing-method selector overflows; the mobile field layout; readable details and history.
    3. Mobile header: the name and mode switch crowd each other.
    4. Resolutions: 44 px month and date navigation.
    5. Homeowner dashboard: balance, statement and payment information easy to find, including for first-time users. Check the intended workflow before calling a missing element a defect.
    6. Navigation: standard spacing, active states and expand/collapse indicators, with no change in behavior.
13. **Constraints**
    - Small changes that reuse existing styles.
    - No duplicate or page-specific overrides where a shared rule works.
    - No new framework or dependencies.
    - No weakening of accessibility, security, authorization or role behavior.
    - No backend, permission, finance or workflow changes.
    - Nothing removed; no broad CSS that leaks into unrelated pages.
14. **Validation**
    - Representative homeowner, board and admin flows.
    - Widths: 320, 375, 390 and 430 px, tablet and desktop.
    - No page overflow; controls usable; keyboard focus works.
    - Long, empty, error and large-value cases.
    - The browser regression suite passes, with any remaining failures reported.
    - Real UI defects told apart from stale test expectations.
    - Business behavior unchanged.

**Expected outcome:** one coherent, consistent, accessible application with the same identity. Fix demonstrable usability defects before cosmetic issues, and no redesign for its own sake.

## Addendum (owner, 2026-12-07): Server tasks buttons

On Server tasks (e.g. Backups and recovery), "Start…" (opens the task's own page: choices or a fresh check) and "Start" (runs after one confirm) look alike and differ in size (a link styled as a button vs a real button). In the UI pass: one button size for both, and clearer words instead of the ellipsis, such as "Choose…"/"Set up…" for tasks that open a page and "Run" for tasks that start after the confirm. Apply the same rule wherever the portal uses the two kinds of action side by side.
