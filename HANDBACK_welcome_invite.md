# Handback: B084, the emailed invitation is the welcome letter (three versions)

Branch `claude/b084-welcome-invite` (from `main` at 3b2126a, 0.83.0). No pull request. VERSION and CHANGELOG are **not** bumped (left for the release integrator); a proposed entry is at the end.

## The versions (subject and first lines, with the default wording and fictional data)

The invitee's relationship to a home decides the version (`community.welcome_letter.home_for`). An active ownership comes first, by start date. Otherwise, an active household-member or tenant contact on an open account. A view-only contact is not at the home.

**1. Owner of record.** Subject: **Welcome to the neighborhood!**

> Dear Test Homeowner,
>
> Welcome to Oak Creek Farms Homeowners Association, and welcome home to 124 Makebelieve Creek Drive! We're so glad you're here, and we hope you'll soon feel part of the neighborhood.
>
> The association looks after the things we all share ... a monthly assessment of $40.00, due on day 1 of each month. ... The quickest way to pay is online in the owner portal, where you can also set up autopay ...
>
> Our governing documents (...) ... at portal-dev.oakcreekhoa.com. If you ever have a question, board@oakcreekhoa.com is happy to help.
>
> You can now set up your Homeowner Account on our portal:
>
> [button: Create your Account]
>
> *This link works once and expires on December 22, 2026. You'll choose a password, then a second way to prove it's you.* (small)
>
> Not sure this email is real? Don't click the button: email board@oakcreekhoa.com, or go to portal-dev.oakcreekhoa.com yourself.
>
> We look forward to meeting you. Welcome to the neighborhood!

**2. Household member or tenant at a home.** Subject: **Welcome to the neighborhood!** (the board's own wording for household members, edited separately)

> Dear Hana Household,
>
> Welcome to Oak Creek Farms Homeowners Association, and welcome home to 124 Makebelieve Creek Drive! We're so glad you're here, and we hope you'll soon feel part of the neighborhood.
>
> The owner portal is where the community shares news, events and meetings, and where you can find our governing documents (...) and the neighborhood's rules. It's at portal-dev.oakcreekhoa.com. If you ever have a question, board@oakcreekhoa.com is happy to help.
>
> You can now set up your account on our portal:
>
> [button: Create your Account], then the small expiry line, then the same "Not sure this email is real?" line
>
> We look forward to meeting you. Welcome to the neighborhood!

**3. No home (a board member with no home, a former owner, a view-only contact).** Subject: **Your Oak Creek Farms HOA portal account**

> Dear Nadia Nohome,
>
> Oak Creek Farms Homeowners Association's board has set up an account for you on the community's owner portal. The portal is where the community shares news, events and meetings, and where you can find our governing documents.
>
> The portal's address is portal-dev.oakcreekhoa.com.
>
> You can now set up your account on our portal:
>
> [button: Create your account], then the small expiry line, then the "Not sure this email is real?" line
>
> If you weren't expecting this, you can ignore this email; nothing changes unless the button is used.

**Reminder (any invitee).** Subject: **A reminder: your invitation to the Oak Creek Farms HOA portal**

> Dear Test Homeowner,
>
> A friendly reminder from Oak Creek Farms Homeowners Association's board: your account on the community's owner portal (portal-dev.oakcreekhoa.com) is ready for you to set up whenever you have a few minutes.
>
> [button: Create your account]
>
> *This new link works once and expires on ...; any earlier link no longer works. You'll choose a password, then a second way to prove it's you.*
>
> Not sure this email is real? ...
>
> If you'd rather not, or need help, just let the board know. If you weren't expecting this, you can ignore this email.

**Printed letter, page 2 (code box caption):** one line added: "Not sure this letter is real? Type the portal's address yourself rather than scanning, or ask the board." The existing line already says "nobody from the association will ask you for it".

All four emails are multipart: plain text plus the portal's branded HTML layout (logo, footer), using the existing `core.email_html`. The button is the table-based one from that layout, now with a label. The "Not sure this email is real?" line reads `email <contact>` when the Letters contact is an email address, otherwise `contact <contact>`.

## What changed

- **`accounts/invite_email.py`** (new): `compose()` / `message()` for the three versions and the reminder; `note()` (the small expiry line); `verify_line()`; `PHISHING_WORDS`. `accounts/services.send_invitation_email` uses it for the invitation and the reminder. Token minting and hashing, `signin_mail()` (EXP-005) and `invite.sent` (ids only) are unchanged. The token is never logged.
- **`community/welcome_letter.py`**:
  - a new placeholder `{signup}`, in the owner default before the closing paragraph
  - `kind` (`owner`/`household`) on `current/history/save/rendered/preview_pdf`
  - `HOUSEHOLD_DEFAULT_*` (no `{dues}`, `{term}`, `{due_day}` or `{how_to_pay}`)
  - `kind_for(person, lot)` and `home_for(person)`
  - `{signup}` and its lead-in line are left out off the email (printed letter, after-sale email, Welcome page). A wording without `{signup}` gets the sign-up part before its last paragraph: "Homeowner Account" for owners, "your account" for households.
- **`WelcomeLetterVersion.kind`**: migration `community/0045_welcome_letter_kind` (AddField with a default; the append-only trigger is unchanged and still refuses UPDATE). A new audit action `welcome.household_letter_saved`. Masking (`core/maskcopy_fields.py`): `kind` is kept.
- **Letters and certificates**: a new section "Welcome letter for household members" (save, Preview as PDF `?kind=household`, earlier versions, unsaved-changes warning). `{signup}` is listed with its help. The board's preview PDF marks where the button goes.
- **Welcome page** (`help_views._own_welcome_letter`): owners see the owner letter. Household members and tenants now see the household letter; before this, only account viewers who were owners saw a letter.
- **`core/email_html` + `templates/email/base.html`**: buttons can be named (`portal_buttons`), plus a small grey line style (`portal_small`).
- **Removed**: `templates/accounts/email/invitation.txt` and `invitation_reminder.txt`; their text is now in `invite_email`.
- **Roll-out preview**: `rollout.preview(version=..., reminder=...)` shows the letter with sample details.
- **Docs**: D157 amendment and addendum (trade-off, three versions, the phishing pass) in `docs/decisions.md`; `docs/claude/security.md`; `docs/manual/board.md`, `finance.md`, `owners.md`.

## Tests run (local Postgres 16, `-n 4`)

- `python3 regression/run.py --stage ci`: 14 pass, 0 fail (rerun on the final commit).
- `pytest accounts/tests/test_invite_welcome_email.py community/tests/test_welcome_letter.py core/tests/test_email_html.py`: 61 passed.
- The broad run: `accounts/ community/ comms/` plus `core/tests/test_maskcopy.py test_email_html.py test_url_matrix.py test_pdf_house_style.py` and `ledger/tests/test_letters.py test_pay_online_first.py`. Result: 5487 passed, 3 failed, 6 errors.
  - The 3 failures are fixed: the roll-out page test expected the old subject; "dues" in two templates now uses `{% term %}`; `docs/emails.md` has inventory rows for the new sender.
  - The 6 errors were my local Postgres app-role password, not the code.
  - Rerunning those 5 files after the fixes: 63 passed.

## Regression IDs (committed in `regression/ids/`)

- UNIT-18776 to UNIT-18797 and UNIT-18799 to UNIT-18803 (UNIT-18798 was issued by mistake and dropped before commit; never reuse it). These are `accounts/tests/test_invite_welcome_email.py` and the new `community/tests/test_welcome_letter.py` tests. Covered:
  - each version goes to the right person: owner, household member, tenant, view-only contact, no home, former owner
  - the household letter never mentions dues or an amount
  - the household wording is a separate append-only kind with its own audit (and the DB trigger refuses an UPDATE)
  - the no-home version has the greeting, the association, the plain portal address and the verify line
  - the phishing-word lint over all three versions, the reminder and the previews, text and HTML
  - the verify line comes after the button
  - one link per text part, one button href in the HTML
  - a board wording without `{signup}`, and with `{signup}` in the middle
  - cross-owner: A's invitation never names B's home
  - HTML escaping of `<b>` in a name
  - several homes: the first by start date
  - nothing in the audit or logs
  - no link in the after-sale email; no signup text in the printed letter
  - the board preview, the Letters page and the household Welcome page
- Renamed checks keep their IDs: UNIT-295, UNIT-8935, UNIT-18780, UNIT-18782, and the core email-html invitation check.
- MAN-639 "welcome letter invitation on a phone" (`regression/manual.yaml`).
- Catalogue: `regression/catalogue/welcome_invite_084.yaml` (5 features).

## Notes and follow-ups for review

- **The link in the HTML part.** The `href` appears once. The shared base template still prints the address as copyable text under every button ("If the button does not work, copy this address..."), as all branded emails do. I kept it.
- **Test-box masked copy (EXP-005).** Masking replaces every `WelcomeLetterVersion` body with the owner `DEFAULT_BODY`. On a masked test copy, any saved household rows would therefore carry the owner default, which includes dues. Production is unaffected. Fixing it needs a per-row default in `core/maskcopy`; that is not done here.
- **Configuration export/import** (`community/config_transfer.py`) still carries only the owner letter. Adding the household letter changes the export format; that is not done here.
- **Unset dues.** When dues aren't set, the owner default reads "a monthly assessment of set by the board". This is the existing `values()` behavior, unchanged.
- **Who gets the household letter.** Household members (`authorized`) and tenants are treated as "at the home". View-only contacts are not, so they get the no-home invitation.

## Proposed CHANGELOG entry (0.84.0, MINOR)

- Invitations are now a warm welcome, in three versions (owner 2026-12-08, D157 amended):
  - an owner of record gets the board's welcome letter with their name, home and dues and a "Create your Account" button where the new `{signup}` placeholder is
  - household members and tenants get a new, editable "Welcome letter for household members", with no dues
  - anyone else gets a short invitation that says who it is from and where the portal is
- Every invitation and the reminder say how to check the email is real, and avoid words that make an email look like phishing.
- The household letter is on Letters and certificates and on a household member's Welcome page.
