# Security review: release 0.84.0 (`origin/main...origin/claude/integ-084`)

Read-only review, 2026-12-08. Scope: D177 sole board member, D176 neighbors import,
board menu, sign-up fixes (middleware branding allow-list, phone `finish_setup`),
the welcome letter as the invitation email (judged against the amended D157 rule).
No product code changed.

**Counts:** high 0 · medium 3 · low 6 · info 4

## Findings

1. **Medium: the "ended a colleague's seat" guard is beaten by a future end date.**
   `core/sole_board.py:121-129` (`_removed`), `community/forms.py:181`, `community/services.py:1762-1798`.
   Scenario: board of A and B. A ends B's seat with `ended_on` 100 days ahead (the form accepts any
   date). `seat.ended` is audited today, so the 90-day window runs from today; on day 100 B's seat
   lapses, A is sole and `removed_a_colleague` is already False. Same for any end date over 90 days out.
   Fix: measure the window from the later of `occurred_at` and the metadata `ended_on`
   (or query `BoardSeat` rows ended by the actor with `ended_on` within 90 days of today), and
   refuse future `ended_on` for someone else's seat unless the reason is "term ends".

2. **Medium: the sole board member alone can reset anyone's second factor and receive the enrollment code.**
   `accounts/mfa_reset.py:121-129` through `core/setup_mode.py:157-162`.
   Before 0.84 this always-two floor (D111) gave way only in initial setup mode. Now, whenever one
   seat is active, that member (fresh check) starts and approves a reset of the sysadmin's,
   the manager's or any owner's login and gets the code: account takeover with no second person,
   no wait, and the subject finds out only afterwards. The module docstring says recovery is
   unchanged; this is a recovery path. Fix (confirm with the owner): leave `mfa_reset.approve`
   (and `accounts/suspension.py:384` unlocks) out of D177, or add a notice wait (for example 72 h,
   emailed to the subject and the sysadmin) before the code is issued.

3. **Medium: the self-grant exception is not limited to the member's own home.**
   `community/services.py:88-110` (`SOLE_BOARD_SELF`: ownership, account contact, office).
   Scenario: the sole board member records an ownership or account contact for themselves on
   another lot. They then see that household's account, statements and documents, and cast that
   lot's vote. That breaks "every owner vote unchanged" and the cross-owner rule in substance.
   It is recorded and audited, but the rule ends only when a second member is seated.
   Fix: allow ownership/contact self-grants only on a lot where they are already on the deed (or
   only with a supporting deed upload), and email that lot's current owners on every such grant.

4. **Low: solo approvals are recorded on any form post where `own_matter()` is merely evaluated.**
   `core/sole_board.py:228-246`, called from `core/conflicts.py:285-294`, `shares_a_home` (`:276-281`),
   and the register import check (`community/register_import.py:629,866-890`).
   Scenario: the register import's check step (a POST) evaluates own-matter for every lot and
   household person, so `SoloApproval` rows and `sole_board.approved_alone` events are written
   for steps never taken. The next board member's acknowledgement list is padded and misleading.
   Fix: record only where a step is actually advanced (in `conflicts.refuse` and the explicit
   `record_alone` calls). Make `own_matter()` a pure check.

5. **Low: race between the solo check and a second seat.**
   `core/sole_board.py:96-104` (per-request cache), `community/services.py:1720-1746`.
   The sole person is read once per request with no lock. A seat recorded at the same moment
   doesn't stop a solo step already running. Fix: re-read active seats inside the step's
   transaction in `record()` (or `select_for_update` on `BoardSeat`) and refuse if the count
   is no longer 1.

6. **Low: seats ended by a person merge escape the guard.**
   `community/merges.py:470` ends the duplicate's seat with `.update()` and no `seat.ended` event,
   so `_removed` never sees it. `party_refusal` and the "both have a login" refusal make this hard
   to exploit, but the guard relies on one audit action name. Fix: base the guard on `BoardSeat`
   rows (who ended them and when), or audit `seat.ended` from the merge as well.

7. **Low: `set_neighbors` has no own-matter check, and the import now applies it in bulk.**
   `arc/signoffs.py:110-139`, `arc/neighbor_import.py:406-428`. This predates 0.84 and is now
   wider. A board member can choose their own home's neighbors, who are the people asked to sign
   off their ARC requests. Fix: call `conflicts.refuse` for the actor's own lot (D177 still
   overrides it with a fresh check), or list own-home rows as "another board member imports this".

8. **Low: the neighbors import is all-or-nothing.**
   `arc/neighbor_import.py:301-303, 559-560`. Any problem row clears `wanted` and `run_import` refuses,
   so one bad row stops the whole file. That is safe, but the coordinator asked whether one bad row
   stops the rest, and it does. Limits are fine: 2 MB, 2,000 rows, 40 columns, 30 also-affected,
   5-digit lot numbers, scan gate, `arc.configure` (board) on every view, and audit carries
   counts only. Fix if wanted: import the clean rows and list the skipped ones, or keep this and
   document it.

9. **Low: phone path `finish_setup` doesn't re-check the second factor.**
   `accounts/phone_views.py:227-237`, `accounts/views.py:343`. It is gated on the enrollment window
   (`enrollment.allowed`) and `usable_from <= now`, so it can't finish outside the window or before
   the phone counts. But if `has_phone_factor` is False (the feature is switched off between steps),
   the window is cleared and the next request logs the person out. That fails closed and nobody
   gains access. Fix: check `has_second_factor(request.user)` before calling `finish_setup`, as
   `account_setup_done` does.

10. **Info: `_asked` ContextVar is never reset per request.**
   `core/sole_board.py:145-160`. In a sync worker the value set during one person's request
   carries into the next request on that thread. It is only read when no actor is passed, and only
   changes refusal wording, so nothing leaks today. Fix: reset it in `CurrentRequestMiddleware`.

11. **Info: middleware branding allow-list is fine.**
   `accounts/middleware.py:27-43`. The three names are existing anonymous, GET-only views of the
   current logo, icon and background (`community/branding_views.py:80-127`). They hold no personal
   data and are served sandboxed with nosniff. A half-set-up session reaches nothing more than images.

12. **Info: the invitation email is fine against amended D157.**
   `accounts/invite_email.py`, `core/email_html.py`, `templates/email/base.html`.
   - Escaping: the HTML is autoescaped, with `linebreaksbr` on small lines and URL pieces built safely.
   - Placeholders: `fill` is a single regex pass, so a name containing `{how_to_pay}` isn't expanded.
     The `\x00signup\x00` marker can't be matched by a placeholder.
   - Token: it lives in memory and in the email only; `invite.sent` audit is unchanged.
   - Letter choice: owner/household/no-home is picked from the invitee's own active ownership or
     authorised/tenant contact (`home_for`). `owner_names` lists only co-owners of that same lot.
     I found no path that shows another home.
   - Residual (owner-accepted): a mistyped invitation address sends the name, home and dues to a
     stranger.
   - Minor: a display name containing a newline, used in a board subject via `{salutation}`, would
     make Django refuse the header and fail that one send. Consider stripping newlines in `fill`
     for the subject.

13. **Info: D177 checks that passed.**
   - Only active `BoardSeat` rows count (`core/policy.py:1143`), so the manager, sysadmin and
     auditor are never counted.
   - A future-starting seat doesn't count.
   - Every solo path goes through `may_act_alone`, which needs a fresh passkey or app check;
     a phone code doesn't qualify.
   - `refuse_real_money` and `refuse_live_keys` still key on `setup_mode.on()`, so setup mode's
     real-money refusals are unchanged.
   - A board seat for oneself is still refused (not in `SOLE_BOARD_SELF`).
   - The manager and owners gain nothing.
   - Records are append-only `SoloApproval` with ids, area and action only.
